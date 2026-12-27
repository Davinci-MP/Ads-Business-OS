"""D-126: tin tổng kết chi tiêu từng khách gửi riêng cho Admin (1 lần/ngày, không đọc lại Sheet)."""
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.connectors.sheets import SheetsAPIError
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.services.app_settings import save_telegram_daily_report_config
from app.services.daily_customer_report import (
    DAILY_REPORT_ADMIN_SUMMARY_ACTION, DAILY_REPORT_SKIPPED_ACTION, TELEGRAM_SAFE_LEN, _mark, _vn_amount,
    build_admin_summary_messages, run_daily_customer_report_job, run_daily_report_retry_tick,
)
from test_daily_report_public_sheet import (  # noqa: F401 — fixtures dùng lại
    ADMIN, FakeSheets, _key, add, at, customer_msgs, tab_rows, world,
)


def stale_rows(dates):
    """Tab có header lạ ở C3 (cấu trúc không tin cậy) → thiếu dòng hôm qua vẫn là NO_YESTERDAY_ROW (D-128 không đoán là 0)."""
    rows = tab_rows(dates)
    rows[2][2] = "Mã khác"
    return rows

HEADER = "Báo cáo chi tiêu ngày 21/12"


def summary_msgs(tg):
    return [m for m in tg.sent_messages if m["chat_id"] == ADMIN and m["text"].startswith("Báo cáo chi tiêu ngày")]


def summary_rows(db):
    return db.scalars(select(AuditLog).where(AuditLog.action == DAILY_REPORT_ADMIN_SUMMARY_ACTION)).all()


def _sid(c):
    return c.public_sheet_url.split("/d/")[1].split("/")[0]


@pytest.fixture
def morning(world):
    db, tg = world
    save_telegram_daily_report_config(db, enabled=True, send_time="09:20", min_updated_ratio_pct=0)
    db.commit()
    return db, tg


def _rows(spend, balance, day="21/12"):
    rows = tab_rows(["20/12", day], spend=spend, balance=balance)
    return rows


def test_format_amounts_sorting_totals_and_sent_immediately_when_nothing_waiting(morning):
    db, tg = morning
    add(db, "NIKA", "9001", {"NIKA T12": _rows(9161105, 4567610)})
    add(db, "BIG", "9002", {"BIG T12": _rows(12000000, 100000)})
    add(db, "JOKER", "9003", {"JOKER T12": _rows(0, 5000000)})            # chi tiêu 0, số dư an toàn → lọc
    add(db, "DEBT", "9004", {"DEBT T12": _rows(0, -1200000)})             # chi tiêu 0, số dư âm → có gửi cảnh báo
    add(db, "NOBAL", "9005", {"NOBAL T12": tab_rows(["21/12"], spend=250000, balance=None)})  # thiếu số dư
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert res["waiting"] == 0 and res["admin_summary_sent"] is True
    requested = list(FakeSheets.requested)
    (msg,) = summary_msgs(tg)
    lines = msg["text"].split("\n")
    assert lines[0] == HEADER
    assert lines[1] == "• BIG: Tiêu: 12.000.000 đ - Còn: 100.000 đ"                 # chi tiêu giảm dần lên trước
    assert lines[2] == "• NIKA: Tiêu: 9.161.105 đ - Còn: 4.567.610 đ"
    assert lines[3] == "• NOBAL: Tiêu: 250.000 đ - Còn: —"                           # không đoán 0 khi thiếu số dư
    assert lines[4:6] == ["• DEBT: Không có chi tiêu - Còn: -1.200.000 đ", "• JOKER: Không có chi tiêu"]
    total = Decimal(12000000) + Decimal(9161105) + Decimal(250000)
    assert total == Decimal(21411105)
    assert lines[-1] == "Tổng chi tiêu ngày 21/12: 21.411.105 đ · Đã gửi: 4/5 khách"
    assert len(summary_rows(db)) == 1 and summary_rows(db)[0].entity_id == "2026-12-22"
    # dựng tin không đọc lại Sheet; chạy lại không gửi đúp
    assert FakeSheets.requested == requested
    run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 21))
    run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 50))
    assert len(summary_msgs(tg)) == 1 and len(summary_rows(db)) == 1


def test_waits_for_retry_to_finish_then_sends_exactly_once(morning):
    db, tg = morning
    ok = add(db, "OKAY", "9101", {"OKAY T12": _rows(500000, 2000000)})
    a = add(db, "LATE_A", "9102", {"LATE_A T12": stale_rows(["20/12"])})
    b = add(db, "LATE_B", "9103", {"LATE_B T12": stale_rows(["20/12"])})
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (res["waiting"], res["admin_summary_sent"]) == (2, False) and summary_msgs(tg) == []
    # khe 1 (09:50): chỉ LATE_A có số → vẫn còn LATE_B chờ → chưa tổng kết
    FakeSheets.registry[_sid(a)] = FakeSheets({"LATE_A T12": _rows(300000, 1000000)})
    r1 = run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 50))
    assert (r1["sent"], r1["still_waiting"], r1["admin_summary_sent"]) == (1, 1, False) and summary_msgs(tg) == []
    # khe 2 (10:20): LATE_B có số → hết chờ → tổng kết đúng 1 lần
    FakeSheets.registry[_sid(b)] = FakeSheets({"LATE_B T12": _rows(0, 7000000)})
    r2 = run_daily_report_retry_tick(db, notifier=tg, now=at(22, 10, 20))
    assert (r2["still_waiting"], r2["admin_summary_sent"]) == (0, True)
    (msg,) = summary_msgs(tg)
    assert "• OKAY: Tiêu: 500.000 đ - Còn: 2.000.000 đ" in msg["text"]
    assert "• LATE_A: Tiêu: 300.000 đ - Còn: 1.000.000 đ" in msg["text"]
    assert "• LATE_B: Không có chi tiêu" in msg["text"]
    assert msg["text"].endswith("Tổng chi tiêu ngày 21/12: 800.000 đ · Đã gửi: 2/3 khách")
    for t in ((10, 21), (10, 50), (17, 0), (17, 5)):
        run_daily_report_retry_tick(db, notifier=tg, now=at(22, *t))
    assert len(summary_msgs(tg)) == 1 and len(summary_rows(db)) == 1


@pytest.mark.parametrize("close_at", [(17, 0), (17, 1), (18, 30)])
def test_day_close_at_1700_sends_even_if_customers_still_waiting_or_failing(morning, close_at):
    db, tg = morning
    add(db, "SENT_OK", "9201", {"SENT_OK T12": _rows(1000000, 3000000)})
    add(db, "NOROW", "9202", {"NOROW T12": stale_rows(["20/12"])})
    add(db, "NOTAB", "9203", {"NOTAB T11": tab_rows(["21/12"])})
    add(db, "BROKEN", "9204", {"BROKEN T12": _rows(1, 1)}, fail=SheetsAPIError("quota", status_code=429))
    res = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (res["waiting"], res["admin_summary_sent"]) == (3, False)
    run_daily_report_retry_tick(db, notifier=tg, now=at(22, 16, 50))  # còn khách chờ → chưa tổng kết
    assert summary_msgs(tg) == []
    r = run_daily_report_retry_tick(db, notifier=tg, now=at(22, *close_at))
    (msg,) = summary_msgs(tg)
    lines = msg["text"].split("\n")
    assert lines[1] == "• SENT_OK: Tiêu: 1.000.000 đ - Còn: 3.000.000 đ"
    assert lines[2:5] == ["• BROKEN: Lỗi đọc Sheet", "• NOROW: Lỗi cấu trúc Sheet", "• NOTAB: Thiếu tab tháng"]
    assert lines[-1] == "Tổng chi tiêu ngày 21/12: 1.000.000 đ · Đã gửi: 1/4 khách · Chưa xong: 3"
    assert summary_rows(db)[0].detail["trigger"] == "DAY_CLOSE" and summary_rows(db)[0].detail["still_waiting"] == 3
    run_daily_report_retry_tick(db, notifier=tg, now=at(22, close_at[0], close_at[1] + 1))
    run_daily_customer_report_job(db, notifier=tg, now=at(22, close_at[0], close_at[1] + 2))
    assert len(summary_msgs(tg)) == 1 and len(summary_rows(db)) == 1
    assert r["status"] in ("completed", "outside_retry_window", "slot_already_run", "nothing_waiting")


def test_no_summary_when_no_customer_in_scope(morning):
    db, tg = morning
    run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    run_daily_report_retry_tick(db, notifier=tg, now=at(22, 17, 5))
    assert summary_msgs(tg) == [] and summary_rows(db) == []


def test_long_summary_is_split_under_telegram_limit(morning):
    db, _ = morning
    for i in range(160):
        db.add(Customer(id=1000 + i, name=f"KHACH_{i:03d}"))
        _mark(db, DAILY_REPORT_SKIPPED_ACTION, "customer", f"2026-12-22:{1000 + i}",
              {"reason": "SAFE", "summary": {"name": f"KHACH_{i:03d}_" + "X" * 30, "outcome": "SKIPPED_FILTERED",
                                              "yesterday_totals": {}, "balance": "1000000", "currency": "VND"}})
    db.commit()
    messages, stats = build_admin_summary_messages(db, "2026-12-22")
    assert len(messages) > 1 and stats["customers"] == 160 and stats["messages"] == len(messages)
    assert all(len(m) <= 4096 for m in messages) and all(len(m) <= TELEGRAM_SAFE_LEN + 100 for m in messages)
    assert messages[0].startswith(f"{HEADER} (1/{len(messages)})")
    assert messages[-1].split("\n")[-1].startswith("Tổng chi tiêu ngày 21/12: 0 đ · Đã gửi: 0/160 khách")
    assert not any("Tổng chi tiêu" in m for m in messages[:-1])
    assert sum(m.count("• KHACH_") for m in messages) == 160


def test_vn_amount_formatting_decimal_half_up_and_negative():
    assert _vn_amount(Decimal("9161105")) == "9.161.105 đ"
    assert _vn_amount(Decimal("1234.5")) == "1.235 đ"       # ROUND_HALF_UP, không banker's rounding
    assert _vn_amount(Decimal("-1200000")) == "-1.200.000 đ"
    assert _vn_amount(Decimal("0")) == "0 đ"
    assert _vn_amount(Decimal("1234.565"), "USD") == "1.234,57 USD"
