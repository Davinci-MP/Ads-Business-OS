"""Đối chiếu số dư Sheet với chi tiêu Meta hôm nay và danh sách khách âm ngân sách."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.connectors.sheets import SheetsAPIError, SheetsAuthError
from app.models.ad_account import AdAccount
from app.models.app_setting import AppSetting
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.spend import SpendSnapshot
from app.models.via import SyncedAdAccount
from app.services import customer_sheets, topup_reconciliation as recon
from app.services.app_settings import FX_RATES_BY_MONTH_KEY, GLOBAL_FX_RATES_KEY, set_fx_rates_for_month
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401
from test_staff_telegram_messages import BASE, ctx  # noqa: F401

URL = f"{BASE}/topup-candidates"
TODAY = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()


@pytest.fixture()
def money(ctx, monkeypatch):  # noqa: F811
    """Hai khách, mỗi khách một TKQC USD; tỷ giá 25.000, phí 4%."""
    w, mine, other, connector = ctx
    set_fx_rates_for_month(w.db, TODAY.strftime("%Y-%m"), {"USD": 25000})
    w.db.commit()
    sheets = {mine.id: tab("750000"), other.id: tab("5000000")}

    def read(customer, period=None):
        value = sheets[customer.id]
        if isinstance(value, Exception):
            raise value
        return {"tab": value}

    monkeypatch.setattr(customer_sheets, "read_customer_direct_sheet_tab", read)
    return w, mine, other, connector, sheets


def tab(balance, daily=None):
    totals = {} if balance is None else {"current_balance": {"value": balance}}
    return {"tab_source_totals": totals, "daily": daily or []}


def spend(w, index, amount, *, day=TODAY, currency="USD", act=None):
    synced = w.accounts[index]
    act = act or synced.act_id
    account = w.db.query(AdAccount).filter_by(meta_ad_account_id=f"act_{act}").one()
    campaign = Campaign(meta_campaign_id=f"daily_sync_{act}_{day.isoformat()}", name="daily", ad_account_id=account.id,
                        customer_id=synced.customer_id, recognition_status=RECOGNITION_CONFIRMED,
                        report_period_start=day, report_period_end=day)
    w.db.add(campaign)
    w.db.flush()
    w.db.add(SpendSnapshot(campaign_id=campaign.id, snapshot_at=datetime.now(timezone.utc), currency=currency,
                           spend_amount=Decimal(amount), source="META_API_DATED", data_status="VERIFIED"))
    w.db.commit()


def rows(w, user=None, **params):
    response = w.client.get(URL, headers=headers(user or w.staff), params=params)
    assert response.status_code == 200, response.text
    return {item["customer_id"]: item for item in response.json()["items"]}


def test_negative_budget_is_computed_with_fx_and_fee(money):
    w, mine, *_ = money
    spend(w, 0, "40")
    row = rows(w)[mine.id]
    assert row["sheet_balance"] == "750000.00"
    assert (row["today_meta_spend"], row["today_meta_fee"], row["today_meta_total"]) == (
        "1000000.00", "40000.00", "1040000.00")
    assert row["remaining_budget"] == "-290000.00"
    assert row["is_negative"] is True and row["complete"] is True and row["connected"] is True
    assert row["spend_by_currency"] == {"USD": "40.00"} and row["meta_error"] is None and row["warnings"] == []


def test_positive_budget(money):
    w, mine, _, _, sheets = money
    sheets[mine.id] = tab("2000000")
    spend(w, 0, "40")
    row = rows(w)[mine.id]
    assert (row["remaining_budget"], row["is_negative"]) == ("960000.00", False)


def test_spend_already_in_the_sheet_is_not_deducted_twice(money):
    w, mine, _, _, sheets = money
    recorded = [{"business_date": TODAY.isoformat(), "spend_vnd": "600000", "billing_by_currency": {"VND": "624000"}}]
    sheets[mine.id] = tab("750000", recorded)
    spend(w, 0, "40")
    row = rows(w)[mine.id]
    assert row["sheet_recorded_today"] == "624000.00"
    assert row["remaining_budget"] == "334000.00"  # 750000 − (1040000 − 624000)


def test_decimal_half_up_for_vnd_accounts(money):
    w, mine, _, _, sheets = money
    sheets[mine.id] = tab("104.13")
    spend(w, 0, "100.13", currency="VND")
    row = rows(w)[mine.id]
    assert row["today_meta_total"] == "104.14"  # 104.1352
    assert (row["remaining_budget"], row["is_negative"]) == ("-0.01", True)


@pytest.mark.parametrize("failure,message", [
    (SheetsAPIError("boom"), recon.READ_ERROR),
    (SheetsAuthError("denied"), recon.AUTH_ERROR),
    (tab(None), recon.NO_BALANCE_ERROR),
])
def test_sheet_errors_are_reported_never_zero(money, failure, message):
    w, mine, _, _, sheets = money
    sheets[mine.id] = failure
    spend(w, 0, "40")
    row = rows(w)[mine.id]
    assert row["sheet_error"] == message
    assert row["sheet_balance"] is None and row["remaining_budget"] is None and row["is_negative"] is None
    preview = w.client.post(f"{BASE}/preview", headers=headers(w.staff),
                            json={"customer_id": mine.id, "type": "topup_reminder"})
    assert preview.status_code == 409


def test_missing_meta_data_is_flagged_not_assumed_zero(money):
    w, mine, *_ = money
    yesterday = TODAY - timedelta(days=1)
    spend(w, 0, "999", day=yesterday)
    w.accounts[0].spend_today = 123.0  # cache không có ngày: không được dùng
    w.db.commit()
    row = rows(w)[mine.id]
    assert row["today_meta_spend"] is None and "chưa đồng bộ" in row["meta_error"]
    assert (row["remaining_budget"], row["is_negative"], row["complete"]) == ("750000.00", None, False)


def test_partial_meta_data_still_flags_a_certain_deficit(money):
    w, mine, *_ = money
    extra = SyncedAdAccount(act_id="5550001111", via_profile_id=w.accounts[0].via_profile_id, customer_id=mine.id,
                            name="Chưa sync", currency="USD", account_status=1, status_dot="LIVE")
    w.db.add(extra)
    w.db.commit()
    spend(w, 0, "40")
    row = rows(w)[mine.id]
    assert row["is_negative"] is True and row["complete"] is False and "1/2" in row["meta_error"]


def test_unknown_currency_rate_is_an_error(money):
    w, mine, *_ = money
    spend(w, 0, "40", currency="XYZ")
    row = rows(w)[mine.id]
    assert "Thiếu tỷ giá XYZ" in row["meta_error"]
    assert row["today_meta_spend"] is None and row["is_negative"] is None


def test_customer_without_sheet_or_accounts(money):
    w, mine, *_ = money
    mine.public_sheet_url = None
    w.accounts[0].customer_id = None
    w.db.commit()
    row = rows(w)[mine.id]
    assert row["sheet_error"] == recon.NO_SHEET_ERROR and "chưa được gán" in row["meta_error"]
    assert row["remaining_budget"] is None


def test_scope_and_permission(money):
    w, mine, other, *_ = money
    assert list(rows(w)) == [mine.id]
    assert list(rows(w, customer_id=mine.id)) == [mine.id]
    for customer_id in (other.id, 999999):
        assert w.client.get(URL, headers=headers(w.staff), params={"customer_id": customer_id}).status_code == 403
        body = {"customer_id": customer_id, "type": "topup_reminder"}
        for action in ("preview", "send"):
            assert w.client.post(f"{BASE}/{action}", headers=headers(w.staff), json=body).status_code == 403
    assert set(rows(w, user=w.owner)) >= {mine.id, other.id}
    assert w.client.get(URL).status_code == 401
    w.staff.permissions = ["can_view_finance"]
    w.db.commit()
    assert w.client.get(URL, headers=headers(w.staff)).status_code == 403


def test_reminder_message_uses_the_same_figure_as_the_list(money):
    w, mine, _, connector, _ = money
    spend(w, 0, "40")
    body = {"customer_id": mine.id, "type": "topup_reminder"}
    preview = w.client.post(f"{BASE}/preview", headers=headers(w.staff), json=body)
    assert preview.status_code == 200, preview.text
    data = preview.json()
    assert "-290,000 đ" in data["preview_text"] and "HẾT NGÂN SÁCH" in data["preview_text"]
    assert w.client.post(f"{BASE}/send", headers=headers(w.staff),
                         json={**body, "preview_digest": data["preview_digest"]}).status_code == 200
    assert connector.sent_messages[0]["text"] == data["preview_text"]


def test_default_fx_rate_is_called_out(money):
    w, mine, *_ = money
    w.db.query(AppSetting).filter(AppSetting.key.in_([FX_RATES_BY_MONTH_KEY, GLOBAL_FX_RATES_KEY])).delete()
    w.db.commit()
    spend(w, 0, "1")
    assert any("USD đang dùng mặc định" in text for text in rows(w)[mine.id]["warnings"])


def test_slow_sheet_times_out_without_blocking_the_others(money, monkeypatch):
    import threading

    w, mine, other, _, _ = money
    release = threading.Event()

    def read(customer, period=None):
        if customer.id == mine.id:
            release.wait(5)
        return {"tab": tab("100")}

    monkeypatch.setattr(customer_sheets, "read_customer_direct_sheet_tab", read)
    monkeypatch.setattr(recon, "SHEET_DEADLINE_SECONDS", 0.5)
    try:
        found = rows(w, user=w.owner)
    finally:
        release.set()
    assert found[mine.id]["sheet_error"] == recon.TIMEOUT_ERROR
    assert found[other.id]["sheet_balance"] == "100.00"
