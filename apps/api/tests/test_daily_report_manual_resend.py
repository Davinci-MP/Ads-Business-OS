"""D-130: nhân viên nhập số liệu trễ → Admin kiểm tra Sheet, gửi lại cho khách và nhận tin tổng kết "(Cập nhật)"."""
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.connectors.sheets import SheetsAPIError
from app.connectors.telegram import TelegramAPIError, TelegramDeliveryPaused
from app.models.customer import Customer
from app.models.finance import AuditLog, TelegramOutbox
from app.services import daily_customer_report as report
from app.services.app_settings import save_telegram_daily_report_config
from test_daily_report_public_sheet import (  # noqa: F401 — fixtures dùng lại
    ADMIN, FakeSheets, _key, add, admin_msgs, at, customer_msgs, tab_rows, world,
)
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

MORNING, LATE = at(27, 9, 10), at(27, 10, 5)


@pytest.fixture
def day(world):
    db, tg = world
    save_telegram_daily_report_config(db, enabled=True, send_time="09:10", min_updated_ratio_pct=0)
    db.commit()
    return db, tg


def book(name, spend=None, balance=5_000_000):
    """spend=None: tab tháng hợp lệ nhưng chưa có dòng hôm qua (26/12)."""
    return {f"{name} T12": tab_rows(["25/12"] + ([] if spend is None else ["26/12"]), spend=spend or 0, balance=balance)}


def edit_sheet(customer, workbook, fail=None):
    sid = customer.public_sheet_url.split("/d/")[1].split("/")[0]
    FakeSheets.registry[sid] = FakeSheets(workbook, fail=fail)


def summaries(tg):
    return [m["text"] for m in tg.sent_messages if m["chat_id"] == ADMIN and m["text"].startswith("Báo cáo chi tiêu ngày")]


def resend(db, tg, now=LATE, **kw):
    return report.resend_updated_daily_report(db, actor="web:boss", notifier=tg, now=now, **kw)


def actions(db, action):
    return db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()


def test_check_sheets_is_read_only_and_reports_every_status(day):
    db, tg = day
    add(db, "SPEND", "9001", book("SPEND", 1_500_000))
    add(db, "IDLE", "9002", book("IDLE"))
    add(db, "DEBT", "9003", book("DEBT", balance=-700_000))
    add(db, "NOTAB", "9004", {"NOTAB T11": tab_rows(["25/11"])})
    add(db, "BROKEN", "9005", book("BROKEN"), fail=SheetsAPIError("quota", status_code=429))
    bad = book("BADHDR")
    bad["BADHDR T12"][2][2] = "Mã khác"
    add(db, "BADHDR", "9006", bad)
    add(db, "NOBAL", "9007", book("NOBAL", balance=None))
    db.add(Customer(name="NOLINK", telegram_chat_id="9008", telegram_username="u9008"))
    db.commit()
    before = db.scalar(select(func.count()).select_from(AuditLog))

    result = report.check_daily_report_sheets(db, now=LATE)
    assert tg.sent_messages == [] and not db.new and not db.dirty
    assert db.scalar(select(func.count()).select_from(AuditLog)) == before
    assert db.scalar(select(func.count()).select_from(TelegramOutbox)) == 0
    items = {i["name"]: i for i in result["customers"]}
    assert {n: i["sheet_status"] for n, i in items.items()} == {
        "SPEND": "OK", "IDLE": "OK", "DEBT": "OK", "NOBAL": "OK", "NOTAB": "NO_MONTH_TAB",
        "BROKEN": "READ_ERROR", "BADHDR": "STRUCTURE_ERROR", "NOLINK": "NO_SHEET"}
    spend = items["SPEND"]
    assert (spend["yesterday_spend"], spend["balance"], spend["currency"]) == ("1500000", "5000000", "VND")
    assert spend["will_send"] is True and spend["already_sent_today"] is False and spend["yesterday_row_missing"] is False
    assert (items["IDLE"]["yesterday_row_missing"], items["IDLE"]["yesterday_spend"], items["IDLE"]["will_send"]) == (True, "0", False)
    assert items["DEBT"]["will_send"] is True and items["DEBT"]["balance"] == "-700000"
    for name in ("NOTAB", "BROKEN", "BADHDR", "NOLINK"):  # lỗi → null, không đoán 0
        assert items[name]["yesterday_spend"] is None and items[name]["will_send"] is False and items[name]["error_detail"]
    assert "số dư" in items["NOBAL"]["error_detail"]
    assert result["counts"] == {"total": 8, "with_spend": 1, "zero_spend": 3, "already_sent": 0,
                                "pending_send": 2, "resendable": 2, "issues": 4, "possible_missing_input": 0}


def test_late_entry_is_sent_and_admin_gets_updated_summary_with_new_amounts(day):
    """Sáng: LATE chưa có dòng nên bị lọc như khách không tiêu; EARLY đã gửi số cũ. Nhân viên nhập xong rồi Admin bấm gửi lại."""
    db, tg = day
    late = add(db, "LATE", "9001", book("LATE"))
    early = add(db, "EARLY", "9002", book("EARLY", 1_000_000))
    run = report.run_daily_customer_report_job(db, notifier=tg, now=MORNING)
    assert (run["sent"], run["skipped_filtered"], run["admin_summary_sent"]) == (1, 1, True)
    assert "• LATE: Không có chi tiêu" in summaries(tg)[0]

    edit_sheet(late, book("LATE", 2_500_000, 3_000_000))
    edit_sheet(early, book("EARLY", 1_200_000, 4_000_000))
    result = resend(db, tg)
    assert [m["chat_id"] for m in customer_msgs(tg)] == ["9002", "9001"]  # EARLY không bị gửi đúp
    assert "2,500,000 đ" in customer_msgs(tg)[-1]["text"]
    assert (result["sent"], result["skipped"], result["skipped_already_sent"], result["errors"]) == (1, 1, 1, 0)
    assert result["admin_summary"] == "SENT" and result["counts"]["already_sent"] == 2 and result["counts"]["pending_send"] == 0
    assert summaries(tg)[1].split("\n") == [
        "Báo cáo chi tiêu ngày 26/12 (Cập nhật)",
        "• LATE: Tiêu: 2.500.000 đ - Còn: 3.000.000 đ",
        "• EARLY: Tiêu: 1.200.000 đ - Còn: 4.000.000 đ",
        "Tổng chi tiêu ngày 26/12: 3.700.000 đ · Đã gửi: 2/2 khách"]

    again = resend(db, tg)  # bấm lần nữa: không khách nào nhận thêm
    assert again["sent"] == 0 and len(customer_msgs(tg)) == 2
    assert report.run_daily_customer_report_job(db, notifier=tg, now=at(27, 10, 6))["sent"] == 0
    report.run_daily_report_retry_tick(db, notifier=tg, now=at(27, 17, 1))
    assert len(summaries(tg)) == 3  # lượt tự động không gửi thêm tổng kết


def test_include_already_sent_resends_and_is_audited_with_actor(day):
    db, tg = day
    paid = add(db, "PAID", "9001", book("PAID", 1_000_000))
    add(db, "IDLE", "9002", book("IDLE"))
    report.run_daily_customer_report_job(db, notifier=tg, now=MORNING)
    edit_sheet(paid, book("PAID", 1_100_000))
    result = resend(db, tg, include_already_sent=True)
    assert result["sent"] == 1 and result["skipped_filtered"] == 1  # khách không tiêu, số dư an toàn vẫn bị lọc
    assert [m["chat_id"] for m in customer_msgs(tg)] == ["9001", "9001"]
    (row,) = actions(db, report.DAILY_REPORT_MANUAL_RESEND_ACTION)
    assert row.actor == "web:boss" and row.entity_id == f"2026-12-27:{paid.id}:9001"
    assert row.detail["resend"] is True and row.detail["summary"]["yesterday_totals"] == {"VND": "1100000"}
    assert "Tiêu: 1.100.000 đ" in summaries(tg)[-1]


def test_first_summary_of_the_day_has_no_updated_label(day):
    db, tg = day
    add(db, "A", "9001", book("A", 1_000_000))
    resend(db, tg)
    assert summaries(tg)[0].startswith("Báo cáo chi tiêu ngày 26/12\n")


def test_read_error_on_refresh_keeps_last_good_amount(day):
    db, tg = day
    c = add(db, "A", "9001", book("A", 1_000_000))
    report.run_daily_customer_report_job(db, notifier=tg, now=MORNING)
    edit_sheet(c, book("A", 9), fail=SheetsAPIError("quota", status_code=429))
    result = resend(db, tg, include_already_sent=True)
    assert (result["sent"], result["errors"], result["sheet_issues"]) == (0, 1, 1)
    assert "• A: Tiêu: 1.000.000 đ" in summaries(tg)[-1]


def test_before_send_time_does_not_lock_idle_customer_out_of_the_main_run(day):
    db, tg = day
    idle = add(db, "IDLE", "9001", book("IDLE"))
    broken = add(db, "BROKEN", "9002", book("BROKEN"), fail=SheetsAPIError("x", status_code=500))
    resend(db, tg, now=at(27, 8, 0))
    assert "• IDLE: Không có chi tiêu" in summaries(tg)[0] and "• BROKEN: Lỗi đọc Sheet" in summaries(tg)[0]
    edit_sheet(idle, book("IDLE", 800_000))
    edit_sheet(broken, book("BROKEN", 300_000))
    run = report.run_daily_customer_report_job(db, notifier=tg, now=MORNING)
    assert run["sent"] == 2 and run["admin_summary_sent"] is True
    assert summaries(tg)[1].startswith("Báo cáo chi tiêu ngày 26/12 (Cập nhật)\n")


def test_waiting_customer_is_cleared_and_missing_row_never_alerts(day):
    db, tg = day
    add(db, "IDLE", "9001", book("IDLE"))
    c = add(db, "BROKEN", "9002", book("BROKEN"), fail=SheetsAPIError("x", status_code=500))
    report.run_daily_customer_report_job(db, notifier=tg, now=MORNING)
    assert report._waiting_customer_ids(db, "2026-12-27") == [c.id]
    edit_sheet(c, book("BROKEN"))
    resend(db, tg)
    assert report._waiting_customer_ids(db, "2026-12-27") == []
    notices = [m["text"] for m in admin_msgs(tg)]
    assert len(notices) == 1 and "LỖI ĐỌC SHEET" in notices[0] and "IDLE" not in notices[0]


def test_telegram_failure_is_counted_and_not_reported_as_sent(day, monkeypatch):
    db, tg = day
    add(db, "OK", "9001", book("OK", 1_000_000))
    add(db, "FAIL", "9002", book("FAIL", 1_000_000))
    original = tg.send_message

    def flaky(chat_id, text, **kw):
        if str(chat_id) in ("9002", ADMIN):
            raise TelegramAPIError("blocked")
        return original(chat_id, text, **kw)

    monkeypatch.setattr(tg, "send_message", flaky)
    result = resend(db, tg)
    assert (result["sent"], result["delivery_failed"], result["errors"], result["admin_summary"]) == (1, 1, 1, "QUEUED")


def test_paused_or_busy_sends_nothing(day, monkeypatch):
    db, tg = day
    add(db, "A", "9001", book("A", 1_000_000))
    monkeypatch.setattr(report, "telegram_delivery_paused", lambda db: True)
    with pytest.raises(TelegramDeliveryPaused):
        resend(db, tg)
    monkeypatch.setattr(report, "telegram_delivery_paused", lambda db: False)

    held, release = threading.Event(), threading.Event()

    def other_run():
        with report._RUN_LOCK:
            held.set()
            release.wait(10)

    thread = threading.Thread(target=other_run)
    thread.start()
    held.wait(10)
    try:
        with pytest.raises(report.DailyReportBusy):
            resend(db, tg)
        assert report.run_daily_customer_report_job(db, notifier=tg, now=MORNING)["status"] == "busy"
        assert report.run_daily_report_retry_tick(db, notifier=tg, now=at(27, 9, 45))["status"] == "busy"
    finally:
        release.set()
        thread.join()
    assert tg.sent_messages == []
    assert resend(db, tg)["sent"] == 1


def test_sent_lock_survives_a_crash_while_building_the_summary(day, monkeypatch):
    db, tg = day
    add(db, "A", "9001", book("A", 1_000_000))
    with monkeypatch.context() as m:
        m.setattr(report, "_send_admin_summary", lambda *a, **k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            resend(db, tg)
    assert resend(db, tg)["sent"] == 0 and len(customer_msgs(tg)) == 1


def test_multiple_currencies_are_never_summed():
    cust = Customer(id=1, name="MIX")
    data = {"sheet_status": "OK", "yesterday_totals": {"USD": "12.50", "VND": "100"}, "month_balance_value": "5",
            "yesterday_row_missing": False, "sheet_error": None}
    item = report._check_item(cust, data, pending=["1"])
    assert (item["yesterday_spend"], item["currency"], item["yesterday_totals"]) == ("100", "VND", {"USD": "12.50", "VND": "100"})
    item = report._check_item(cust, {**data, "yesterday_totals": {"USD": "12.50"}}, pending=["1"])
    assert (item["yesterday_spend"], item["currency"], item["balance_currency"]) == ("12.50", "USD", "VND")


def test_api_is_admin_only_and_passes_actor(workspace, monkeypatch):
    w = workspace
    calls = []
    monkeypatch.setattr(report, "check_daily_report_sheets", lambda db: {"customers": []})

    def fake(db, **kw):
        calls.append(kw)
        if len(calls) == 3:
            raise report.DailyReportBusy("Đang có lượt gửi báo cáo ngày khác chạy.")
        return {"sent": 0}

    monkeypatch.setattr(report, "resend_updated_daily_report", fake)
    base = "/api/v1/telegram/daily-report"
    w.staff.permissions = ["can_send_telegram"]
    w.db.commit()
    for path in ("check-sheets", "resend-updated"):
        assert w.client.post(f"{base}/{path}", headers=headers(w.staff)).status_code == 403
    assert calls == []
    assert w.client.post(f"{base}/check-sheets", headers=headers(w.owner)).status_code == 200
    assert w.client.post(f"{base}/resend-updated", headers=headers(w.owner)).status_code == 200
    assert w.client.post(f"{base}/resend-updated", headers=headers(w.owner), json={"include_already_sent": True}).status_code == 200
    assert calls == [{"actor": "web:owner", "include_already_sent": False}, {"actor": "web:owner", "include_already_sent": True}]
    assert w.client.post(f"{base}/resend-updated", headers=headers(w.owner)).status_code == 409
    assert w.client.post(f"{base}/resend-updated", headers=headers(w.owner), json={"include_already_sent": "yes"}).status_code == 422
