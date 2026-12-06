from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.models import AdAccount, Campaign, Customer, SpendSnapshot, SyncedAdAccount
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.services import customer_sheets
from app.services.dashboard_customer_finance import customer_finance
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

BASE = "/api/v1/dashboard/customer-finance"
NOV = (date(2026, 11, 1), date(2026, 11, 30))


@pytest.fixture
def ctx(workspace, monkeypatch):  # noqa: F811
    w = workspace
    for c in w.customers:
        c.is_active = False
    w.tabs, w.reads = {}, []

    def read(target, *, period):
        w.reads.append(target.id)
        tab = w.tabs.get((target.id, period))
        if tab is None:
            raise RuntimeError("Fixture inaccessible Sheet")
        return {"tab": tab, "tab_title": "Fixture"}

    monkeypatch.setattr(customer_sheets, "read_customer_direct_sheet_tab", read)
    return w


def add_customer(w, name, balance="0", spend="500", meta="500", currency="VND", period="2026-11"):
    c = Customer(name=name, public_sheet_url="https://docs.google.com/spreadsheets/d/FIXTURE_SHEET/edit#gid=1")
    w.db.add(c); w.db.flush()
    act = str(7000000000 + c.id)
    account = AdAccount(meta_ad_account_id=f"act_{act}", name=name, timezone_name="Asia/Ho_Chi_Minh")
    synced = SyncedAdAccount(act_id=act, name=name, via_profile_id=w.accounts[0].via_profile_id,
                             customer_id=c.id, currency=currency, status_dot="LIVE")
    w.db.add_all([account, synced]); w.db.flush()
    if balance is not None:
        w.tabs[c.id, period] = {"source_periods": [period], "tab_source_totals": {
            "current_balance": {"value": balance, "currency": currency},
            "spend_vnd": {"value": spend, "currency": currency},
        }}
    if meta is not None:
        month = date.fromisoformat(period + "-01")
        import calendar
        seed(w, c, account, month, month.replace(day=calendar.monthrange(month.year, month.month)[1]), meta, currency, monthly=True)
    w.db.commit()
    return c, account


def seed(w, customer, account, first, last, amount, currency="VND", monthly=False, source=None):
    act = account.meta_ad_account_id.removeprefix("act_")
    prefix = "monthly_sync" if monthly else "daily_sync"
    camp = Campaign(meta_campaign_id=f"{prefix}_{act}_{first}", name="Fixture",
                    ad_account_id=account.id, customer_id=customer.id, recognition_status="CONFIRMED",
                    report_period_start=first, report_period_end=last)
    w.db.add(camp); w.db.flush()
    snap = SpendSnapshot(campaign_id=camp.id, snapshot_at=datetime(first.year, first.month, first.day, 12, tzinfo=timezone.utc),
                         spend_amount=Decimal(amount), currency=currency, data_status="VERIFIED",
                         source=source or ("META_API" if monthly else "META_API_DATED"))
    w.db.add(snap); w.db.flush()
    return camp, snap


def test_totals_and_all_top_three_orders_are_exact_and_unknown_is_not_zero(ctx):
    w = ctx
    balances = ["-900", "-300", "-500", "-10", "700", "1000", "600", "0", None]
    metas = ["550", "100", "600", "490", "1200", "150", "500", "500", None]
    customers = [add_customer(w, f"Finance customer {i}", balance, meta=meta)[0]
                 for i, (balance, meta) in enumerate(zip(balances, metas))]
    inactive, _ = add_customer(w, "Inactive", "9000000", meta="9000000")
    inactive.is_active = False; w.db.commit()
    response = w.client.get(BASE, headers=headers(w.owner), params={"date_from": "2026-11-01", "date_to": "2026-11-30"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["budget_by_currency"] == {"VND": "590"}
    assert data["sheet_spend_by_currency"] == {"VND": "4000"}
    assert data["coverage"] == {"customers": 9, "budget": 8, "spend": 8, "reconciliation": 8}
    ids = lambda key: [row["customer_id"] for row in data[key]["VND"]]
    assert ids("top_debt") == [customers[i].id for i in [0, 2, 1]]
    assert ids("top_surplus") == [customers[i].id for i in [5, 4, 6]]
    assert ids("top_discrepancy") == [customers[i].id for i in [4, 1, 5]]
    assert [r["amount"] for r in data["top_discrepancy"]["VND"]] == ["700", "-400", "-350"]
    assert inactive.id not in w.reads


def test_decimal_precision_and_currency_groups_do_not_mix(ctx):
    w = ctx
    add_customer(w, "Large VND", "9007199254740993", spend="9007199254740993", meta="9007199254740993")
    add_customer(w, "VND debt", "-10.5", spend="0", meta="0")
    add_customer(w, "USD", "12.34", spend="10.01", meta="15.01", currency="USD")
    data = customer_finance(w.db, *NOV)
    assert data["budget_by_currency"] == {"VND": "9007199254740983", "USD": "12.34"}
    assert data["sheet_spend_by_currency"] == {"VND": "9007199254740993", "USD": "10.01"}
    assert data["top_discrepancy"]["USD"][0]["amount"] == "5.00"


def test_staff_uses_resolved_scope_before_reading_sheets_and_empty_scope_is_empty(ctx):
    w = ctx
    mine, _ = add_customer(w, "Assigned", "-20", meta="600")
    other, _ = add_customer(w, "Outside scope", "-9999999", meta="9999999")
    w.staff.assigned_customer_ids = [mine.id]; w.db.commit()
    response = w.client.get(BASE, headers=headers(w.staff), params={"date_from": "2026-11-01", "date_to": "2026-11-30"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["budget_by_currency"] == {"VND": "-20"}
    assert data["sheet_spend_by_currency"] == {"VND": "500"}
    assert data["coverage"]["customers"] == 1
    assert w.reads == [mine.id] and other.name not in response.text
    w.staff.assigned_customer_ids = []; w.db.commit(); w.reads.clear()
    response = w.client.get(BASE, headers=headers(w.staff))
    assert response.status_code == 200 and response.json()["coverage"]["customers"] == 0
    assert response.json()["top_debt"] == {} and w.reads == []


def test_date_range_crosses_months_without_summing_monthly_balances_or_leaking_spend(ctx):
    w = ctx
    c, account = add_customer(w, "Cross month", "900", spend="99999", meta=None)
    w.tabs[c.id, "2026-11"]["daily"] = [
        {"business_date": "2026-11-29", "spend_vnd": "999"}, {"business_date": "2026-11-30", "spend_vnd": "100"}]
    w.tabs[c.id, "2026-12"] = {"source_periods": ["2026-12"], "tab_source_totals": {
        "current_balance": {"value": "-20"}, "spend_vnd": {"value": "77777"}},
        "daily": [{"business_date": "2026-12-01", "spend_vnd": "200"}, {"business_date": "2026-12-02", "spend_vnd": "888"}]}
    seed(w, c, account, date(2026, 11, 30), date(2026, 11, 30), "150")
    seed(w, c, account, date(2026, 12, 1), date(2026, 12, 1), "180")
    seed(w, c, account, *NOV, "999999", monthly=True)
    w.db.commit()
    data = customer_finance(w.db, date(2026, 11, 30), date(2026, 12, 1))
    assert data["budget_month"] == "2026-12" and data["budget_by_currency"] == {"VND": "-20"}
    assert data["sheet_spend_by_currency"] == {"VND": "300"}
    assert data["top_discrepancy"]["VND"][0]["amount"] == "30"


def test_monthly_totals_do_not_masquerade_as_day_spend_or_missing_meta(ctx):
    w = ctx
    add_customer(w, "Monthly only", "0", spend="1000", meta=None)
    data = customer_finance(w.db, date(2026, 11, 10), date(2026, 11, 10))
    assert data["budget_by_currency"] == {"VND": "0"}
    assert data["sheet_spend_by_currency"] == data["top_discrepancy"] == {}
    assert data["coverage"] == {"customers": 1, "budget": 1, "spend": 0, "reconciliation": 0}
    full = customer_finance(w.db, *NOV)
    assert full["sheet_spend_by_currency"] == {"VND": "1000"} and full["top_discrepancy"] == {}


def test_linked_db_snapshot_is_used_without_external_read_and_monthly_daily_are_not_double_counted(ctx, monkeypatch):
    w = ctx
    c, account = add_customer(w, "DB snapshot", "-10", meta="550")
    c.public_sheet_url = None
    source = SheetReportSource(period="2026-11", spreadsheet_id="FIXTURE", name="Fixture", mapping_version="v1", mapping_config={})
    w.db.add(source); w.db.flush()
    tab = {**w.tabs[c.id, "2026-11"], "sheet_id": 123, "source_sheet": "Customer tab"}
    w.db.add_all([SheetReportCustomerLink(source_id=source.id, sheet_id=123, source_title="Customer tab", customer_id=c.id),
        SheetReportSnapshot(source_id=source.id, read_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
                            mapping_version="v1", mapping_config={}, quality="READY", report={"customers": [tab]})])
    seed(w, c, account, date(2026, 11, 5), date(2026, 11, 5), "200")
    w.db.commit()
    data = customer_finance(w.db, *NOV)
    assert w.reads == [] and data["budget_by_currency"] == {"VND": "-10"}
    assert data["top_discrepancy"]["VND"][0]["amount"] == "50"  # 550, not 550 + 200


def test_invalid_dates_are_rejected(ctx):
    response = ctx.client.get(BASE, headers=headers(ctx.owner), params={"date_from": "2026-12-02", "date_to": "2026-12-01"})
    assert response.status_code == 400 and ctx.reads == []


def test_missing_fx_and_unverified_meta_cannot_create_a_reconciliation_amount(ctx, monkeypatch):
    from app.services import dashboard_customer_finance as service
    w = ctx
    c, account = add_customer(w, "No FX", "100", spend="100", meta="10", currency="USD")
    w.tabs[c.id, "2026-11"]["tab_source_totals"]["spend_vnd"]["currency"] = "VND"
    monkeypatch.setattr(service, "get_fx_rates_for_month", lambda *a: {"USD": 25450})  # display default, not Admin-configured
    data = customer_finance(w.db, *NOV)
    assert data["coverage"]["spend"] == 1 and data["coverage"]["reconciliation"] == 0
    assert data["top_discrepancy"] == {}
    from app.services.app_settings import set_fx_rates_for_month
    set_fx_rates_for_month(w.db, "2026-11", {"USD": 25450}, updated_by="fixture")
    w.db.commit()
    configured = customer_finance(w.db, *NOV)
    assert configured["top_discrepancy"]["VND"][0]["amount"] == "254400"
    w.db.query(SpendSnapshot).filter(SpendSnapshot.campaign_id.in_(
        w.db.query(Campaign.id).filter(Campaign.customer_id == c.id))).update({"data_status": "UNVERIFIED"}, synchronize_session=False)
    w.db.commit()
    assert customer_finance(w.db, *NOV)["top_discrepancy"] == {}


def test_shared_account_snapshots_from_another_customer_are_excluded(ctx):
    w = ctx
    mine, account = add_customer(w, "Current owner", "10", meta="500")
    other, _ = add_customer(w, "Old owner", "50", meta="500")
    foreign = Campaign(meta_campaign_id="foreign_campaign", name="Old customer data", customer_id=other.id,
                       ad_account_id=account.id, recognition_status="CONFIRMED", report_period_start=NOV[0], report_period_end=NOV[1])
    w.db.add(foreign); w.db.flush()
    w.db.add(SpendSnapshot(campaign_id=foreign.id, snapshot_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
                           spend_amount=Decimal("99999999"), currency="VND", source="META_API", data_status="VERIFIED"))
    w.db.commit()
    data = customer_finance(w.db, *NOV, allowed_customer_ids={mine.id})
    assert data["coverage"]["reconciliation"] == 1 and data["top_discrepancy"] == {}


def test_crm_team_scope_overrides_stale_login_customer_ids(ctx):
    from app.models.staff import StaffMember
    from app.models.team import StaffTeamAssignment
    w = ctx
    mine, _ = add_customer(w, "Team assigned", "25")
    other, _ = add_customer(w, "Outside team", "999999")
    mine.team_id = w.teams[0].id
    other.team_id = w.teams[1].id
    member = StaffMember(name="Team staff", user_id=w.staff.id, status="ACTIVE")
    w.db.add(member); w.db.flush()
    w.db.add(StaffTeamAssignment(staff_id=member.id, team_id=w.teams[0].id, manage_full_team=True))
    w.staff.assigned_customer_ids = [other.id]  # stale login JSON must not grant access
    w.db.commit()
    response = w.client.get(BASE, headers=headers(w.staff), params={"date_from": "2026-11-01", "date_to": "2026-11-30"})
    assert response.status_code == 200
    assert response.json()["budget_by_currency"] == {"VND": "25"}
    assert w.reads == [mine.id] and other.name not in response.text
