"""D-125: khung gửi bù tự theo send_time (send_time+30' → 17:00 VN, mỗi 30'), có log/AuditLog mỗi lượt.

Tái hiện 22/12/2026: send_time sáng sớm, 18 khách vào WAITING_SHEET_UPDATE nhưng không có lượt bù nào trước 11:50.
"""
import contextlib
import logging
from datetime import datetime

import pytest
from sqlalchemy import select

from app.models.finance import AuditLog
from app.services.app_settings import save_telegram_daily_report_config
from app.services.daily_customer_report import (
    DAILY_REPORT_AUDIT_ACTION, DAILY_REPORT_RETRY_RUN_ACTION, DAILY_REPORT_WAITING_ACTION,
    current_retry_slot, retry_window_start, run_daily_customer_report_job, run_daily_report_retry_job,
    run_daily_report_retry_tick,
)
from app.jobs.scheduler import VN_TZ as _VN_NAME
from test_daily_report_public_sheet import (  # noqa: F401 — fixtures dùng lại
    FakeSheets, _key, add, at, customer_msgs, tab_rows, world,
)


def stale_rows(dates):
    """Tab có header lạ ở C3 (cấu trúc không tin cậy) → thiếu dòng hôm qua vẫn là NO_YESTERDAY_ROW (D-128 không đoán là 0)."""
    rows = tab_rows(dates)
    rows[2][2] = "Mã khác"
    return rows


class _Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def caplog():
    """Handler gắn thẳng vào logger của module: không phụ thuộc cấu hình logging do test khác để lại (disabled/propagate)."""
    target = logging.getLogger("app.services.daily_customer_report")
    handler, old = _Records(), (target.level, target.disabled, target.propagate)
    target.addHandler(handler)
    target.setLevel(logging.INFO)
    target.disabled = False
    handler.at_level = lambda *a, **k: contextlib.nullcontext()
    yield handler
    target.removeHandler(handler)
    target.setLevel(old[0]); target.disabled = old[1]; target.propagate = old[2]


def _id(c):
    return c.public_sheet_url.split("/d/")[1].split("/")[0]


@pytest.fixture
def morning(world):
    db, tg = world
    save_telegram_daily_report_config(db, enabled=True, send_time="09:20", min_updated_ratio_pct=0)
    db.commit()
    return db, tg


def test_window_math_follows_send_time():
    from zoneinfo import ZoneInfo
    vn = ZoneInfo(_VN_NAME)
    assert retry_window_start("09:20") == "09:50" and retry_window_start("11:20") == "11:50"
    d = lambda h, m: datetime(2026, 12, 22, h, m, tzinfo=vn)  # noqa: E731
    assert current_retry_slot("09:20", d(9, 49)) is None
    assert current_retry_slot("09:20", d(9, 50)) == 1 and current_retry_slot("09:20", d(10, 19)) == 1
    assert current_retry_slot("09:20", d(10, 20)) == 2
    assert current_retry_slot("09:20", d(16, 50)) == 15
    assert current_retry_slot("09:20", d(17, 0)) == 15 and current_retry_slot("09:20", d(17, 1)) is None
    assert current_retry_slot("09:00", d(17, 0)) == 16  # khe cuối đúng 17:00


def test_send_time_0920_retries_from_0950_and_sends_to_waiting_customers(morning, caplog):
    db, tg = morning
    stale = ["20/12"]  # Sheet chưa có dòng 21/12 (hôm qua) lúc 09:20
    names = ["JOKER", "HUNTER", "XINZHAO"]
    custs = [add(db, n, str(9000 + i), {f"{n} T12": stale_rows(stale)}) for i, n in enumerate(names)]
    ok = add(db, "OKAY", "9100", {"OKAY T12": tab_rows(["21/12"])})
    main = run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    assert (main["sent"], main["waiting"]) == (1, 3)
    assert [m["chat_id"] for m in customer_msgs(tg)] == ["9100"]
    assert db.scalars(select(AuditLog).where(AuditLog.action == DAILY_REPORT_WAITING_ACTION)).all().__len__() == 3

    # Trước 09:50: chưa có lượt bù (không phải 11:50 như bản cũ)
    assert run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 35))["status"] == "outside_retry_window"
    assert run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 49))["status"] == "outside_retry_window"

    # 09:45–09:50: nhân viên cập nhật Sheet, rồi tới 09:50 → bù thành công
    for n, c in zip(names, custs):
        FakeSheets.registry[_id(c)] = FakeSheets({f"{n} T12": tab_rows(["20/12", "21/12"])})
    with caplog.at_level(logging.INFO, logger="app.services.daily_customer_report"):
        r = run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 50))
    assert (r["status"], r["slot"], r["checked"], r["sent"], r["still_waiting"]) == ("completed", 1, 3, 3, 0)
    assert sorted(m["chat_id"] for m in customer_msgs(tg)) == ["9000", "9001", "9002", "9100"]
    assert any("daily_report_retry 2026-12-22 09:50" in rec.getMessage() and "sent=3" in rec.getMessage() for rec in caplog.records)

    # Cùng khe: không chạy lại; gửi đúng 1 tin/khách/ngày
    assert run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 51))["status"] == "slot_already_run"
    run_daily_report_retry_tick(db, notifier=tg, now=at(22, 10, 20))
    assert len(customer_msgs(tg)) == 4
    runs = db.scalars(select(AuditLog).where(AuditLog.action == DAILY_REPORT_RETRY_RUN_ACTION)).all()
    assert sorted(x.entity_id for x in runs) == ["2026-12-22:1", "2026-12-22:2"]
    assert runs[0].detail["sent"] == 3 and runs[0].detail["send_time"] == "09:20"


def test_late_first_tick_still_runs_the_missed_slot_and_still_waiting_is_logged(morning, caplog):
    db, tg = morning
    c = add(db, "SLOW", "9200", {"SLOW T12": stale_rows(["20/12"])})
    run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))
    # scheduler bận/lỡ: tick đầu tiên của khe 1 chỉ tới lúc 10:07 → vẫn chạy bù
    with caplog.at_level(logging.INFO, logger="app.services.daily_customer_report"):
        r = run_daily_report_retry_tick(db, notifier=tg, now=at(22, 10, 7))
    assert (r["status"], r["slot"], r["sent"], r["still_waiting"]) == ("completed", 1, 0, 1)
    assert r["still_waiting_by_status"]["NO_YESTERDAY_ROW"] == 1
    assert any("still_waiting=1" in rec.getMessage() and "NO_YESTERDAY_ROW" in rec.getMessage() for rec in caplog.records)
    FakeSheets.registry[_id(c)] = FakeSheets({"SLOW T12": tab_rows(["21/12"])})
    r2 = run_daily_report_retry_tick(db, notifier=tg, now=at(22, 16, 50))
    assert (r2["slot"], r2["sent"]) == (15, 1)
    assert run_daily_report_retry_tick(db, notifier=tg, now=at(22, 17, 1))["status"] == "outside_retry_window"


def test_retry_error_is_logged_marked_and_does_not_raise(morning, caplog, monkeypatch):
    db, tg = morning
    add(db, "BOOM", "9300", {"BOOM T12": stale_rows(["20/12"])})
    run_daily_customer_report_job(db, notifier=tg, now=at(22, 9, 20))

    def boom(*a, **k):
        raise RuntimeError("sự cố giả lập")
    monkeypatch.setattr("app.services.daily_customer_report.run_daily_report_retry_job", boom)
    with caplog.at_level(logging.ERROR, logger="app.services.daily_customer_report"):
        r = run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 50))
    assert r["status"] == "error" and "RuntimeError" in r["error"]
    assert any("daily_report_retry: lỗi" in rec.getMessage() for rec in caplog.records)
    row = db.scalar(select(AuditLog).where(AuditLog.action == DAILY_REPORT_RETRY_RUN_ACTION))
    assert row.detail["status"] == "error"


def test_disabled_does_not_consume_the_slot(morning):
    db, tg = morning
    save_telegram_daily_report_config(db, enabled=False, send_time="09:20")
    db.commit()
    assert run_daily_report_retry_tick(db, notifier=tg, now=at(22, 9, 50))["status"] == "disabled"
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == DAILY_REPORT_RETRY_RUN_ACTION)) is None


def test_direct_retry_job_respects_dynamic_window(morning):
    db, tg = morning
    assert run_daily_report_retry_job(db, notifier=tg, now=at(22, 9, 40))["status"] == "before_retry_window"
    assert run_daily_report_retry_job(db, notifier=tg, now=at(22, 9, 50))["status"] == "nothing_waiting"
