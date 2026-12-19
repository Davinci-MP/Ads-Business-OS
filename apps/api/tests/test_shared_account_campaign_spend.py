from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import func, select

from app.connectors.meta import MetaAdsConnector, MetaAPIError
from app.models import Campaign, Customer
from app.models.shared_account import CampaignDailySpend, CampaignSpendBatch
from app.services import customer_sheets, spend_reconciliation as recon, via_manager
from app.services.customer_campaign_spend import (
    accounts_for_customer, customer_campaign_spend, recognize_owner, set_members, store_campaign_spend,
)
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

NOV_START, NOV_END, DAY = date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 25)


def payload(day=DAY, primary="60", secondary="40"):
    return {"campaigns": [{"id": "1001", "name": "Sales+VKL+messages"},
                          {"id": "1002", "name": "General campaign"},
                          {"id": "1003", "name": "No spend VKL"}],
            "insights": [{"campaign_id": cid, "date_start": day.isoformat(), "date_stop": day.isoformat(),
                          "spend": spend, "account_currency": "VND"}
                         for cid, spend in (("1001", secondary), ("1002", primary))]}


@pytest.fixture
def shared(workspace, monkeypatch):
    w = workspace
    w.primary, w.secondary = w.customers
    w.primary.name, w.secondary.name = "MESSI", "VKL"
    w.primary.fee_rate, w.secondary.fee_rate = Decimal("0.04"), Decimal("0.08")
    w.account = w.accounts[0]
    w.account.currency, w.account.spend_today, w.account.total_spend = "VND", 999999, 999999
    w.account.service_fee_rate = Decimal("0.99")
    w.accounts[1].customer_id = None
    w.staff.assigned_customer_ids = [w.secondary.id]
    set_members(w.db, w.account, [w.secondary.id])
    for c in w.customers:
        c.public_sheet_url = f"https://docs.google.com/spreadsheets/d/customer_{c.id}/edit#gid=1"
        c.internal_sheet_url = f"https://docs.google.com/spreadsheets/d/internal_{c.id}/edit#gid=2"
    w.db.commit()
    monkeypatch.setattr(via_manager, "decrypt_via_credentials", lambda value: {})
    return w


@pytest.mark.parametrize("name", ["...+VKL+...", "_vkl_", "-VkL-", "[VKL]", "VKL campaign", "campaign VKL"])
def test_customer_name_delimiters_and_case(shared, name):
    assert recognize_owner(shared.db, shared.account, name) == (shared.secondary.id, "AUTO")


def test_only_members_match_and_ambiguity_is_not_double_counted(shared):
    w = shared
    w.db.add(Customer(name="UNASSIGNED")); w.db.flush()
    assert recognize_owner(w.db, w.account, "UNASSIGNED sale") == (w.primary.id, "PRIMARY")
    assert recognize_owner(w.db, w.account, "VKLplus") == (w.primary.id, "PRIMARY")
    assert recognize_owner(w.db, w.account, "MESSI+VKL") == (None, "AMBIGUOUS")
    w.secondary.sheet_tab_name = "OTHER NAME T11"
    assert recognize_owner(w.db, w.account, "[other name]") == (w.secondary.id, "AUTO")


def test_latest_daily_batch_replaces_not_adds_and_keeps_currencies_separate(shared):
    w = shared
    store_campaign_spend(w.db, w.account, NOV_START, NOV_END, payload())
    first = customer_campaign_spend(w.db, w.account, w.primary.id, NOV_START, NOV_END)
    second = customer_campaign_spend(w.db, w.account, w.secondary.id, NOV_START, NOV_END)
    assert first.complete and second.complete
    assert first.by_currency == {"VND": Decimal("60")}
    assert second.by_currency == {"VND": Decimal("40")}
    assert sum(first.by_currency.values()) + sum(second.by_currency.values()) == Decimal("100")
    store_campaign_spend(w.db, w.account, DAY, DAY, payload(primary="70", secondary="45"))
    assert customer_campaign_spend(w.db, w.account, w.secondary.id, NOV_START, NOV_END).by_currency == {"VND": Decimal("45")}
    zero = customer_campaign_spend(w.db, w.account, w.secondary.id, DAY + timedelta(days=1), DAY + timedelta(days=1))
    assert zero.complete and zero.by_currency == {}
    foreign = payload(primary="1", secondary="2")
    foreign["insights"][0]["account_currency"] = "USD"
    store_campaign_spend(w.db, w.account, DAY, DAY, foreign)
    assert customer_campaign_spend(w.db, w.account, w.secondary.id, DAY, DAY).by_currency == {"USD": Decimal("2")}
    with pytest.raises(PermissionError):
        customer_campaign_spend(w.db, w.account, 9999, DAY, DAY)


@pytest.mark.parametrize("bad", ["NaN", "-1", "Infinity"])
def test_invalid_response_leaves_last_verified_batch(shared, bad):
    w = shared
    store_campaign_spend(w.db, w.account, NOV_START, NOV_END, payload())
    invalid = payload(secondary=bad)
    with pytest.raises(ValueError):
        store_campaign_spend(w.db, w.account, NOV_START, NOV_END, invalid)
    assert w.db.scalar(select(func.count(CampaignSpendBatch.id))) == 1
    assert customer_campaign_spend(w.db, w.account, w.secondary.id, DAY, DAY).by_currency["VND"] == 40


def test_shared_account_assignment_and_manual_override_endpoints(shared):
    w = shared
    path = f"/api/v1/ads-check/accounts/{w.account.act_id}"
    result = w.client.patch(path, json={"additional_customer_ids": [w.secondary.id]}, headers=headers(w.owner))
    assert result.status_code == 200, result.text
    assert result.json()["account"]["additional_customer_ids"] == [w.secondary.id]
    saved = w.client.put(f"/api/v1/customers/{w.secondary.id}/ad-accounts", json={"act_ids": [w.account.act_id]}, headers=headers(w.owner))
    assert saved.status_code == 200, saved.text
    assert w.account.customer_id == w.primary.id
    assert w.account.service_fee_rate == Decimal("0.99")
    assert w.secondary.id in {c.id for c in [w.secondary] if w.account in accounts_for_customer(w.db, c.id)}
    store_campaign_spend(w.db, w.account, NOV_START, NOV_END, payload()); w.db.commit()
    rows = w.client.get(path + "/campaigns", headers=headers(w.owner)).json()
    camp = next(c for c in rows if c["meta_campaign_id"] == "1001")
    target = path + f"/campaigns/{camp['id']}"
    assert w.client.patch(target, json={"customer_id": 99999}, headers=headers(w.owner)).status_code == 422
    assert w.client.get(path + "/campaigns", headers=headers(w.staff)).status_code == 403
    assert w.client.patch(target, json={"customer_id": w.primary.id}, headers=headers(w.owner)).status_code == 200
    store_campaign_spend(w.db, w.account, NOV_START, NOV_END, payload())
    assert w.db.get(Campaign, camp["id"]).customer_id == w.primary.id  # sync preserves manual choice
    assert customer_campaign_spend(w.db, w.account, w.primary.id, DAY, DAY).by_currency["VND"] == 100
    assert w.client.patch(target, json={"automatic": True}, headers=headers(w.owner)).status_code == 200
    assert w.db.get(Campaign, camp["id"]).customer_id == w.secondary.id


def sheet_tab(value, act):
    return {"tab_source_totals": {"spend_vnd": {"value": value, "currency": "VND"}},
            "c4_act_ids": [act], "account_rows": []}


def test_get_customers_and_reconcile_month_use_three_independent_sources(shared, monkeypatch):
    w = shared
    store_campaign_spend(w.db, w.account, NOV_START, NOV_END, payload()); w.db.commit()
    reads = []
    def read(customer, *, period):
        assert period == "2026-11"
        reads.append(customer.public_sheet_url)
        return {"tab": sheet_tab("700" if "internal_" in customer.public_sheet_url else "500", w.account.act_id)}
    monkeypatch.setattr(recon, "read_customer_direct_sheet_tab", read)
    response = w.client.post("/api/v1/customers/reconcile-month", json={"month": "2026-11"}, headers=headers(w.owner))
    assert response.status_code == 200, response.text
    result = next(r for r in response.json()["results"] if r["customer_id"] == w.secondary.id)
    assert [Decimal(result[k]) for k in ("meta_spend_vnd", "sheet_spend_vnd", "internal_sheet_spend_vnd")] == [40, 500, 700]
    row = next(c for c in w.client.get("/api/v1/customers?month=2026-11", headers=headers(w.owner)).json() if c["id"] == w.secondary.id)
    assert Decimal(row["meta_spend_vnd"]) == 40
    assert Decimal(row["sheet_spend_vnd"]) == 500
    assert Decimal(row["internal_sheet_spend_vnd"]) == 700
    assert row["internal_sheet_status"] == "OK"
    assert len(reads) == 4
    staff = w.client.get("/api/v1/customers?month=2026-11", headers=headers(w.staff))
    assert staff.status_code == 200 and len(staff.json()) == 1
    assert staff.json()[0]["id"] == w.secondary.id and "MESSI" not in staff.text


def test_sheet_failure_never_substitutes_internal_source(shared, monkeypatch):
    w = shared
    def read(customer, *, period):
        if "customer_" in customer.public_sheet_url:
            raise ValueError("403 thiếu quyền Service Account")
        return {"tab": sheet_tab("700", w.account.act_id)}
    monkeypatch.setattr(recon, "read_customer_direct_sheet_tab", read)
    result = recon.reconcile_customer_sheet_vs_meta(w.db, w.secondary.id, period="2026-11", save_cache=False)
    assert result["sheet_spend_vnd"] is None and "403" in result["sheet_error"]
    assert result["internal_sheet_spend_vnd"] == "700"
    assert result["meta_spend_vnd"] is None and result["meta_error"]


def test_scoped_dashboard_uses_allocated_spend_and_customer_fee(shared):
    w = shared
    store_campaign_spend(w.db, w.account, NOV_START, NOV_END, payload()); w.db.commit()
    path = "/api/v1/dashboard/operational?date_from=2026-11-25&date_to=2026-11-25"
    response = w.client.get(path, headers=headers(w.staff))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["metrics"]["today_spend_by_currency"] == {"VND": "40.00"}
    assert Decimal(data["metrics"]["fee_by_currency"]["VND"]) == Decimal("3.20")
    assert data["metrics"]["total_balance_by_currency"] == {}
    assert {r["customer_id"] for r in data["spend_breakdown_accounts"]} == {w.secondary.id}
    assert "MESSI" not in response.text and "999999" not in response.text
    rows = w.client.get("/api/v1/dashboard/accounts", headers=headers(w.staff)).json()
    assert any(r["meta_ad_account_id"].removeprefix("act_") == w.account.act_id for r in rows)
    assert "MESSI" not in str(rows)


def test_customer_finance_topup_staff_and_telegram_share_allocation(shared, monkeypatch):
    from app.services.dashboard_customer_finance import _meta_spend
    from app.services.topup_reconciliation import _meta_figures
    from app.services.staff_crm import _customer_month_metrics
    from app.services.telegram_bot import TelegramBotAgent
    from app.jobs.sheets_sync import build_customer_rows
    from app.services.daily_customer_report import build_customer_daily_report
    w = shared
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    store_campaign_spend(w.db, w.account, today.replace(day=1), today, payload(today)); w.db.commit()
    period = today.strftime("%Y-%m")
    assert _meta_spend(w.db, w.secondary, period, today, today) == {"VND": Decimal("40")}
    meta = _meta_figures(w.db, [w.secondary], datetime.now(timezone.utc))[w.secondary.id]
    assert meta["spend"] == 40 and meta["fee"] == Decimal("3.20") and meta["error"] is None
    metrics = _customer_month_metrics(w.db, [w.secondary.id], today.replace(day=1), today)
    assert metrics[w.secondary.id]["spend"] == 40
    assert metrics[w.secondary.id]["service_fee"] == Decimal("3.20")
    sheet_rows, _ = build_customer_rows(w.db, w.secondary, today)
    assert sheet_rows[0][5:8] == ["40", "8.00", "43"]
    fake_tab = lambda c, **kw: {
        "tab": {"tab_source_totals": {"spend_vnd": {"value": "500"}, "current_balance": {"value": "700"}}}}
    monkeypatch.setattr(customer_sheets, "read_customer_direct_sheet_tab", fake_tab)
    monkeypatch.setattr(customer_sheets, "read_customer_public_month_tab", fake_tab)  # D-124
    daily = build_customer_daily_report(w.db, w.secondary)
    assert daily["shared_meta_spend"]["month"] == "40.00 VND"
    assert "500" in daily["month_spend"]  # authoritative Sheet report remains unchanged
    agent = TelegramBotAgent(meta_connector=SimpleNamespace(mode="live", get_performance_insights=lambda *a, **kw: pytest.fail("shared reports must use scoped cached spend")))
    rows = agent._account_rows(w.db, w.secondary)
    assert rows[0]["spent"] == 40 and rows[0]["debt"] is None
    text = agent._cmd_report([w.account.act_id, "today"], w.db, w.secondary)
    assert "40 VND" in text and "MESSI" not in text and "60" not in text


def test_connector_requires_complete_pagination_and_retains_decimal_strings():
    calls = []
    def handle(request):
        calls.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/campaigns"):
            return httpx.Response(200, json={"data": [{"id": "1001", "name": "VKL"}]})
        if request.url.params.get("after") == "page2":
            return httpx.Response(200, json={"data": [{"campaign_id": "1001", "spend": "0.12", "date_start": "2026-11-25", "date_stop": "2026-11-25", "account_currency": "USD"}]})
        return httpx.Response(200, json={"data": [], "paging": {"next": "https://graph.facebook.com/next", "cursors": {"after": "page2"}}})
    connector = MetaAdsConnector(access_token="fixture", use_mock=False, transport=httpx.MockTransport(handle))
    data = connector.get_shared_account_campaign_data("123", DAY, DAY)
    assert data["insights"][0]["spend"] == "0.12" and len(calls) == 3
    assert calls[1][1]["time_increment"] == "1" and calls[1][1]["level"] == "campaign"


def test_batch_sync_fetches_campaign_day_data_and_preserves_prior_values_on_error(shared):
    w = shared
    class Connector:
        failed = False
        def get_shared_account_campaign_data(self, act, start, end, **kwargs):
            if self.failed:
                raise MetaAPIError("403 missing ads_read")
            return payload(DAY)
        def get_batch_account_insights(self, *args, **kwargs):
            return {}
    connector = Connector()
    result = via_manager.sync_assigned_live_accounts_batch_insights(w.db, connector=connector, target_date=DAY)
    assert not result["errors"]
    assert customer_campaign_spend(w.db, w.account, w.secondary.id, DAY, DAY).by_currency["VND"] == 40
    connector.failed = True
    result = via_manager.sync_assigned_live_accounts_batch_insights(w.db, connector=connector, target_date=DAY)
    assert "403" in result["errors"][0]
    assert customer_campaign_spend(w.db, w.account, w.secondary.id, DAY, DAY).by_currency["VND"] == 40
    assert not customer_campaign_spend(w.db, w.account, w.secondary.id, DAY, DAY).complete
    assert "403" in customer_campaign_spend(w.db, w.account, w.secondary.id, DAY, DAY).error


def test_wrong_month_and_missing_internal_sheet_are_explicit(shared, monkeypatch):
    w = shared
    w.secondary.internal_sheet_url = None
    monkeypatch.setattr(recon, "read_customer_direct_sheet_tab", lambda c, **kw: {
        "tab": sheet_tab("12345", w.account.act_id), "tab_title": "VKL T10"})
    result = recon.reconcile_customer_sheet_vs_meta(w.db, w.secondary.id, period="2026-11", save_cache=False)
    assert result["sheet_spend_vnd"] is None and "2026-11" in result["sheet_error"]
    assert result["internal_sheet_spend_vnd"] is None and result["internal_sheet_status"] == "MISSING"
    assert not customer_campaign_spend(w.db, w.account, w.secondary.id, date(2099, 1, 1), date(2026, 12, 6)).complete


def test_shared_campaigns_are_not_exposed_by_scoped_ai_tools(shared):
    from app.services.ai.tools.base import ToolContext
    from app.services.ai.tools.staff_tools import staff_search_campaigns, staff_get_campaign_details
    from app.services.ai.tools.customer_tools import customer_get_my_campaigns
    w = shared
    store_campaign_spend(w.db, w.account, NOV_START, NOV_END, payload()); w.db.commit()
    context = ToolContext(role="staff", staff_role="STAFF_OPS", allowed_customer_ids=[w.secondary.id])
    rows = staff_search_campaigns(w.db, context)["campaigns"]
    assert "1002" not in {r["meta_campaign_id"] for r in rows}
    private = w.db.scalar(select(Campaign).where(Campaign.meta_campaign_id == "1002"))
    assert staff_get_campaign_details(w.db, context, private.id)["status"] == "restricted"
    via_manager.upsert_daily_account_snapshot(w.db, w.account, DAY, Decimal("999999"), "daily_sync")
    primary_rows = customer_get_my_campaigns(w.db, ToolContext(role="customer", customer_id=w.primary.id))["campaigns"]
    assert private.id in {r["campaign_id"] for r in primary_rows}
    assert all("VKL" not in r["name"] and not r["name"].startswith("Daily") for r in primary_rows)
    assert "999999" not in str(primary_rows)


def test_telegram_report_total_includes_shared_and_single_account_without_double_count(shared, monkeypatch):
    from app.services.telegram_bot import TelegramBotAgent
    w = shared
    day = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    store_campaign_spend(w.db, w.account, day.replace(day=1), day, payload(day))
    w.accounts[1].customer_id = w.secondary.id
    w.accounts[1].currency = "VND"
    w.db.commit()
    monkeypatch.setattr("app.services.meta_account_policy.validate_account_policy", lambda *a: {})
    meta = SimpleNamespace(mode="live", get_performance_insights=lambda *a, **kw: [
        {"campaign_id": "2001", "campaign_name": "Own single", "account_currency": "VND", "spend": "20", "impressions": 10, "clicks": 2}])
    text = TelegramBotAgent(meta_connector=meta)._cmd_report(["today"], w.db, w.secondary)
    assert "• Chi tiêu: <b>60 VND</b>" in text
    assert "MESSI" not in text and "999999" not in text
