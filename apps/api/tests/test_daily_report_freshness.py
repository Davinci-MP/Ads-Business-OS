"""D-120/D-124: lọc khách tạm ngưng + cổng độ mới số liệu (11:20) + gửi bù 11:50–17:00; số liệu CHỈ từ public_sheet_url."""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.services.app_settings import save_telegram_daily_report_config
from app.services.daily_customer_report import (
    DAILY_REPORT_AUDIT_ACTION, DAILY_REPORT_SKIPPED_ACTION, DAILY_REPORT_WAITING_ACTION,
    run_daily_customer_report_job, run_daily_report_retry_job, should_send_report,
)

VN = ZoneInfo("Asia/Ho_Chi_Minh")
ADMIN = "1000"


def at(h, m=0):
    return datetime(2026, 12, 18, h, m, tzinfo=VN)


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())


READ_ERRORS: dict[int, Exception] = {}


@pytest.fixture
def env(isolated_db, monkeypatch):
    from app.services import customer_sheets
    READ_ERRORS.clear()
    tabs: dict = {}

    def fake_read(customer, *, period, connector=None):  # Sheet khách xem giả: tab đọc "sống" từ `tabs`
        if customer.id in READ_ERRORS:
            raise READ_ERRORS[customer.id]
        return {"tab": tabs[customer.id]}

    monkeypatch.setattr(customer_sheets, "read_customer_public_month_tab", fake_read)
    monkeypatch.setattr(customer_sheets, "prefetch_direct_sheet_tabs", lambda *a, **kw: {"workbooks": 0, "tabs": 0})
    db = isolated_db
    db.query(Customer).update({"is_active": False})
    src = SheetReportSource(period="2026-12", spreadsheet_id="1AbCdEfGhIjKlMnOpQrStUvWxYz", name="T12",
                            mapping_version="v1", mapping_config={}, active=True, sync_enabled=False)
    db.add(src); db.flush()
    save_telegram_daily_report_config(db, enabled=True, send_time="11:20", min_updated_ratio_pct=0)
    db.commit()
    tg = TelegramBotConnector(bot_token="x", admin_chat_id=ADMIN, allowed_chat_ids=[ADMIN], use_mock=True)
    return db, src, tg, tabs


def add_customer(env, name, chat, *, spend=None, balance="5000000", threshold=None, sheet_id=None):
    """spend=None → Sheet CHƯA có dòng hôm qua (17/12); spend='0' → có dòng, chi tiêu 0."""
    db, src, _, tabs = env
    sheet_id = sheet_id or (len(tabs) + 1)
    c = Customer(name=name, telegram_chat_id=chat, telegram_username=f"u{chat}", is_active=True,
                 public_sheet_url=f"https://docs.google.com/spreadsheets/d/SHEET{chat}abcdefghijklmnopqrstuv/edit#gid=1",
                 budget_alert_threshold_vnd=Decimal(threshold) if threshold else None)
    db.add(c); db.flush()
    db.add(SheetReportCustomerLink(source_id=src.id, sheet_id=sheet_id, source_title=name, customer_id=c.id, active=True))
    tabs[c.id] = {"sheet_id": sheet_id, "source_sheet": name, "tab_source_totals": {
        "spend_vnd": {"value": "1000000"}, "current_balance": {"value": balance}},
        "daily": [{"business_date": "2026-12-16", "spend_by_currency": {"VND": "500000"}}]}
    if spend is not None:
        set_yesterday(env, c, spend)
    publish(env)
    return c


def set_yesterday(env, c, spend):
    env[3][c.id]["daily"].append({"business_date": "2026-12-17", "spend_by_currency": {"VND": spend}})


def publish(env):
    """Snapshot đối soát nội bộ (D-124: báo cáo khách KHÔNG đọc nó) — vẫn tạo để chứng minh nó bị bỏ qua."""
    db, src, _, tabs = env
    db.add(SheetReportSnapshot(source_id=src.id, read_at=at(11, 0), mapping_version="v1", mapping_config={},
                               quality="READY", report={"status": "READY", "customers": list(tabs.values())}))
    db.commit()


def customer_msgs(tg):
    return [m for m in tg.sent_messages if m["chat_id"] != ADMIN]


def admin_msgs(tg):
    return [m for m in tg.sent_messages if m["chat_id"] == ADMIN and not m["text"].startswith("Báo cáo chi tiêu ngày")]  # D-126: tổng kết có test riêng


def test_should_send_rules_use_decimal_and_threshold():
    c = Customer(name="x", budget_alert_threshold_vnd=Decimal("1000000"))
    base = {"yesterday_totals": {"VND": "0"}, "month_balance_value": "5000000"}
    assert should_send_report(c, base) == (False, "NO_SPEND_SAFE_BALANCE")
    assert should_send_report(c, {**base, "yesterday_totals": {"VND": "0.01"}}) == (True, "YESTERDAY_SPEND")
    assert should_send_report(c, {**base, "month_balance_value": "-1"}) == (True, "NEGATIVE_BALANCE")
    assert should_send_report(c, {**base, "month_balance_value": "999999.99"}) == (True, "BELOW_THRESHOLD")
    assert should_send_report(c, {**base, "month_balance_value": "1000000"})[0] is False
    assert should_send_report(c, {**base, "month_balance_value": None}) == (False, "BALANCE_UNKNOWN_NO_SPEND")


def test_zero_spend_and_positive_balance_is_skipped(env):
    db, _, tg, _ = env
    c = add_customer(env, "PAUSED_OK", "7001", spend="0", balance="5000000")
    res = run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    assert (res["sent"], res["skipped_filtered"], res["waiting"]) == (0, 1, 0)
    assert customer_msgs(tg) == [] and admin_msgs(tg) == []  # chỉ còn tin tổng kết D-126 (test riêng)
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == DAILY_REPORT_SKIPPED_ACTION)) is not None
    # lượt sau trong ngày không đọc/gửi lại
    assert run_daily_customer_report_job(db, notifier=tg, now=at(11, 21))["sent"] == 0


def test_zero_spend_but_negative_balance_still_sends(env):
    db, _, tg, _ = env
    add_customer(env, "NEG", "7002", spend="0", balance="-300000")
    res = run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    assert res["sent"] == 1 and customer_msgs(tg)[0]["chat_id"] == "7002"


def test_zero_spend_below_threshold_sends_and_spend_positive_sends(env):
    db, _, tg, _ = env
    add_customer(env, "LOW", "7003", spend="0", balance="500000", threshold="1000000")
    add_customer(env, "SPENDING", "7004", spend="250000", balance="9000000")
    res = run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    assert sorted(m["chat_id"] for m in customer_msgs(tg)) == ["7003", "7004"] and res["sent"] == 2


def test_stale_sheet_defers_and_admin_gets_single_grouped_message(env):
    db, _, tg, _ = env
    add_customer(env, "STALE_A", "7005")          # chưa có dòng hôm qua
    add_customer(env, "STALE_B", "7006")
    add_customer(env, "FRESH", "7007", spend="100000")
    res = run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    assert (res["sent"], res["waiting"], res["admin_notified"]) == (1, 2, True)
    assert [m["chat_id"] for m in customer_msgs(tg)] == ["7007"]  # không gửi số cũ cho khách chờ
    assert len(admin_msgs(tg)) == 1
    text = admin_msgs(tg)[0]["text"]
    assert "STALE_A" in text and "STALE_B" in text and "FRESH" not in text
    waiting = db.scalars(select(AuditLog).where(AuditLog.action == DAILY_REPORT_WAITING_ACTION)).all()
    assert len(waiting) == 2 and waiting[0].detail["status"] == "WAITING_SHEET_UPDATE"
    # chạy lại phút sau: không gửi thêm tin Admin, không đọc lại khách đang chờ
    again = run_daily_customer_report_job(db, notifier=tg, now=at(11, 21))
    assert again["admin_notified"] is False and len(admin_msgs(tg)) == 1 and len(customer_msgs(tg)) == 1


def test_retry_sends_exactly_once_after_sheet_updates(env):
    db, _, tg, tabs = env
    stale = add_customer(env, "LATE", "7008")
    paused = add_customer(env, "LATE_PAUSED", "7009")
    run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    assert tg.sent_messages and len(customer_msgs(tg)) == 0
    # chưa có số mới → lượt bù không gửi
    r0 = run_daily_report_retry_job(db, notifier=tg, now=at(11, 50), sync_sheet=False)
    assert (r0["sent"], r0["still_waiting"]) == (0, 2)
    # nhân viên cập nhật Sheet: LATE chi tiêu 400k, LATE_PAUSED chi tiêu 0 + số dư an toàn
    set_yesterday(env, stale, "400000"); set_yesterday(env, paused, "0"); publish(env)
    r1 = run_daily_report_retry_job(db, notifier=tg, now=at(12, 20), sync_sheet=False)
    assert (r1["sent"], r1["skipped_filtered"], r1["still_waiting"]) == (1, 1, 0)
    assert [m["chat_id"] for m in customer_msgs(tg)] == ["7008"]
    # chạy lại (cả lượt retry lẫn lượt chính) → không gửi đúp
    r2 = run_daily_report_retry_job(db, notifier=tg, now=at(12, 50), sync_sheet=False)
    run_daily_customer_report_job(db, notifier=tg, now=at(12, 51))
    assert r2["status"] == "nothing_waiting" and len(customer_msgs(tg)) == 1
    sent_marks = db.scalars(select(AuditLog).where(AuditLog.action == DAILY_REPORT_AUDIT_ACTION)).all()
    assert len(sent_marks) == 1


def test_no_retry_after_17h(env):
    db, _, tg, _ = env
    late = add_customer(env, "TOO_LATE", "7010")
    run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    set_yesterday(env, late, "400000"); publish(env)
    closed = run_daily_report_retry_job(db, notifier=tg, now=at(17, 20), sync_sheet=False)
    assert closed["status"] == "retry_window_closed" and customer_msgs(tg) == []
    assert run_daily_report_retry_job(db, notifier=tg, now=at(11, 30), sync_sheet=False)["status"] == "before_retry_window"
    ok = run_daily_report_retry_job(db, notifier=tg, now=at(17, 0), sync_sheet=False)
    assert ok["sent"] == 1  # mốc 17:00 vẫn nằm trong khung


def test_manual_send_marker_blocks_auto_duplicate(env):
    db, _, tg, _ = env
    c = add_customer(env, "MANUAL", "7011", spend="100000")
    db.add(AuditLog(actor="web_manual_send", action=DAILY_REPORT_AUDIT_ACTION, entity_type="customer",
                    entity_id=f"2026-12-18:{c.id}:7011", detail={"manual": True}))
    db.commit()
    res = run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    assert res["sent"] == 0 and res["skipped_duplicate"] == 1 and customer_msgs(tg) == []


def test_force_bypasses_gate_for_manual_run(env):
    db, _, tg, _ = env
    add_customer(env, "FORCED", "7012")  # chưa có số hôm qua
    res = run_daily_customer_report_job(db, notifier=tg, now=at(9, 0), force=True)
    assert res["sent"] == 1 and admin_msgs(tg) == []


def test_config_endpoint_lists_waiting_customers(env, monkeypatch):
    from app.api.v1 import telegram_bot as api
    db, _, tg, _ = env
    add_customer(env, "WAIT_UI", "7013")
    run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))

    class FakeNow(datetime):
        @classmethod
        def now(cls, tz=None):
            return at(12, 0)
    monkeypatch.setattr(api, "datetime", FakeNow)
    out = api.get_daily_report_config(db)
    assert [w["name"] for w in out["waiting_sheet_update"]] == ["WAIT_UI"]


def test_unknown_balance_with_zero_spend_alerts_admin_once_not_customer(env):
    db, _, tg, _ = env
    add_customer(env, "NO_BALANCE", "7014", spend="0", balance="")  # ô số dư trống
    res = run_daily_customer_report_job(db, notifier=tg, now=at(11, 20))
    assert (res["sent"], res["skipped_filtered"], res["balance_notified"]) == (0, 1, True)
    assert customer_msgs(tg) == [] and len(admin_msgs(tg)) == 1
    assert "NO_BALANCE" in admin_msgs(tg)[0]["text"] and "SỐ DƯ" in admin_msgs(tg)[0]["text"]
    run_daily_customer_report_job(db, notifier=tg, now=at(11, 21))
    run_daily_report_retry_job(db, notifier=tg, now=at(12, 20), sync_sheet=False)
    assert len(admin_msgs(tg)) == 1  # tối đa 1 cảnh báo/ngày
