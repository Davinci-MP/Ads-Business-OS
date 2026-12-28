"""D-128: tab tháng hợp lệ nhưng không có dòng hôm qua = khách không chi tiêu (nhân viên không tạo dòng ngày nghỉ).

Tái hiện HUNTER T12 ngày 21/12/2026: không có dòng 21/12 → trước đây bị nhắc nhầm "CHƯA CẬP NHẬT" và treo chờ đến 17:00.
"""
import pytest

from app.connectors.sheets import SheetsAPIError
from app.models.finance import AuditLog
from app.services.app_settings import save_telegram_daily_report_config
from app.services.daily_customer_report import (
    DAILY_REPORT_AUDIT_ACTION, DAILY_REPORT_SKIPPED_ACTION, DAILY_REPORT_WAITING_ACTION, build_customer_daily_report,
    run_daily_customer_report_job, run_daily_report_retry_tick,
)
from sqlalchemy import select
from test_daily_report_public_sheet import (  # noqa: F401 — fixtures dùng lại
    ADMIN, FakeSheets, _key, add, at, customer_msgs, tab_rows, world,
)


def admin_texts(tg):
    return [m["text"] for m in tg.sent_messages if m["chat_id"] == ADMIN]


def summary_text(tg):
    (msg,) = [t for t in admin_texts(tg) if t.startswith("Báo cáo chi tiêu ngày")]
    return msg


@pytest.fixture
def morning(world):
    db, tg = world
    save_telegram_daily_report_config(db, enabled=True, send_time="09:20", min_updated_ratio_pct=0)
    db.commit()
    return db, tg


def _no_row(spend_balance):
    # chỉ có dòng 20/12; KHÔNG có dòng 21/12 (hôm qua của 22/12)
    return tab_rows(["20/12"], spend=250000, balance=spend_balance)


def test_hunter_no_yesterday_row_positive_balance_is_not_waiting_and_summary_says_no_spend(morning):
    db, tg = morning
    c = add(db, "HUNTER", "9501", {"HUNTER T12": _no_row(5_000_000)})
    data = build_customer_daily_report(db, c, now=at(22, 9, 20))
    assert (data["sheet_status"], data["sheet_fresh"], data["yesterday_row_missing"], data["yesterday_totals"]) == ("OK", True, True, {})
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (res["sent"], res["waiting"], res["skipped_filtered"], res["admin_notified"]) == (0, 0, 1, False)
    assert customer_msgs(tg) == []                                        # số dư an toàn → không gửi nhóm khách
    texts = admin_texts(tg)
    assert not any("CHƯA CẬP NHẬT" in t or "Chưa có số liệu" in t for t in texts)
    assert summary_text(tg).split("\n") == ["Báo cáo chi tiêu ngày 21/12", "• HUNTER: Không có chi tiêu",
                                            "Tổng chi tiêu ngày 21/12: 0 đ · Đã gửi: 0/1 khách"]
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == DAILY_REPORT_WAITING_ACTION)) is None
    # không còn khách chờ → lượt bù không có gì để làm và không báo lỗi
    assert run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 50))["status"] == "nothing_waiting"
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == DAILY_REPORT_WAITING_ACTION)) is None


def test_no_yesterday_row_negative_balance_still_sends_alert_and_summary_shows_balance(morning):
    db, tg = morning
    add(db, "DEBT", "9502", {"DEBT T12": _no_row(-1_200_000)})
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (res["sent"], res["waiting"]) == (1, 0)
    (cm,) = customer_msgs(tg)
    assert cm["chat_id"] == "9502" and "DEBT" in cm["text"]
    assert "• DEBT: Không có chi tiêu - Còn: -1.200.000 đ" in summary_text(tg)
    assert summary_text(tg).endswith("Tổng chi tiêu ngày 21/12: 0 đ · Đã gửi: 1/1 khách")


def test_no_yesterday_row_balance_below_threshold_sends_alert(morning):
    db, tg = morning
    c = add(db, "LOWBAL", "9503", {"LOWBAL T12": _no_row(800_000)})
    c.budget_alert_threshold_vnd = 1_000_000
    db.commit()
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (res["sent"], res["waiting"]) == (1, 0)
    assert "• LOWBAL: Không có chi tiêu - Còn: 800.000 đ" in summary_text(tg)


def test_no_yesterday_row_unknown_balance_keeps_admin_balance_notice_and_no_customer_message(morning):
    db, tg = morning
    add(db, "NOBAL", "9504", {"NOBAL T12": _no_row(None)})
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (res["sent"], res["waiting"], res["balance_notified"]) == (0, 0, True)
    assert customer_msgs(tg) == []
    notice = next(t for t in admin_texts(tg) if "KHÔNG ĐỌC ĐƯỢC SỐ DƯ" in t)
    assert "NOBAL" in notice
    assert "• NOBAL: Không có chi tiêu - Còn: —" in summary_text(tg)
    skipped = db.scalar(select(AuditLog).where(AuditLog.action == DAILY_REPORT_SKIPPED_ACTION))
    assert skipped.detail["reason"] == "BALANCE_UNKNOWN_NO_SPEND"


def test_real_errors_still_wait_and_alert_admin_separately(morning):
    """READ_ERROR và NO_MONTH_TAB giữ nguyên: treo chờ gửi bù + cảnh báo riêng Admin."""
    db, tg = morning
    add(db, "HUNTER", "9505", {"HUNTER T12": _no_row(5_000_000)})                     # không tiêu → không chờ
    broken = add(db, "BROKEN", "9506", {"BROKEN T12": _no_row(5_000_000)}, fail=SheetsAPIError("quota", status_code=429))
    add(db, "TEST", "9507", {"TEST T11": _no_row(5_000_000)})                          # thiếu tab tháng
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (res["waiting"], res["admin_notified"], res["read_error_notified"], res["no_month_tab_notified"]) == (2, False, True, True)
    texts = admin_texts(tg)
    assert not any("CHƯA CẬP NHẬT" in t for t in texts)
    assert any("LỖI ĐỌC SHEET" in t and "BROKEN" in t and "HUNTER" not in t for t in texts)
    assert any("THIẾU TAB THÁNG" in t and "TEST" in t for t in texts)
    assert not any(t.startswith("Báo cáo chi tiêu ngày") for t in texts)               # còn 2 khách chờ → chưa tổng kết
    # khe 09:50: lỗi hết, nhưng TEST vẫn thiếu tab → vẫn chờ; tới 17:00 chốt ngày
    FakeSheets.registry[broken.public_sheet_url.split("/d/")[1].split("/")[0]].fail = None
    r = run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 50))
    assert r["still_waiting"] == 1 and r["still_waiting_by_status"]["NO_MONTH_TAB"] == 1
    run_daily_report_retry_tick(db, notifier=tg, now=at(22, 17, 0))
    s = summary_text(tg)
    assert "• TEST: Thiếu tab tháng" in s and "• HUNTER: Không có chi tiêu" in s and "• BROKEN: Không có chi tiêu" in s
