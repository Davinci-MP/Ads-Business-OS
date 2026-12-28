"""D-127: Admin tự đặt giờ gửi tin tổng kết báo cáo ngày (admin_summary_time); để trống = mặc định D-126."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models.finance import AuditLog
from app.services.app_settings import get_telegram_daily_report_config, save_telegram_daily_report_config
from app.services.daily_customer_report import (
    DAILY_REPORT_ADMIN_SUMMARY_ACTION, _send_admin_summary_if_due, run_daily_customer_report_job,
    run_daily_report_retry_tick,
)
from test_daily_report_public_sheet import (  # noqa: F401 — fixtures dùng lại
    ADMIN, FakeSheets, _key, add, at, tab_rows, world,
)


def stale_rows(dates):
    """Tab có header lạ ở C3 (cấu trúc không tin cậy) → thiếu dòng hôm qua vẫn là NO_YESTERDAY_ROW (D-128 không đoán là 0)."""
    rows = tab_rows(dates)
    rows[2][2] = "Mã khác"
    return rows
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401


def summaries(tg):
    return [m for m in tg.sent_messages if m["chat_id"] == ADMIN and m["text"].startswith("Báo cáo chi tiêu ngày")]


def rows(db):
    return db.scalars(select(AuditLog).where(AuditLog.action == DAILY_REPORT_ADMIN_SUMMARY_ACTION)).all()


def _cfg(db, summary_time):
    save_telegram_daily_report_config(db, enabled=True, send_time="09:20", admin_summary_time=summary_time)
    db.commit()


def _sid(c):
    return c.public_sheet_url.split("/d/")[1].split("/")[0]


def _ticks(db, tg, *times):
    for h, m in times:
        now = at(22, h, m)
        run_daily_customer_report_job(db, notifier=tg, now=now)
        run_daily_report_retry_tick(db, notifier=tg, now=now)


# --- lưu/đọc cấu hình ---

def test_config_roundtrip_keep_clear_and_validation(world):
    db, _ = world
    assert get_telegram_daily_report_config(db)["admin_summary_time"] == ""
    _cfg(db, "12:30")
    assert get_telegram_daily_report_config(db) == {
        "enabled": True, "send_time": "09:20", "admin_summary_time": "12:30", "min_updated_ratio_pct": 0, "notify_staff_chat_id": "",
        "staff_reminder_enabled": False, "staff_reminder_time": "08:50"}
    save_telegram_daily_report_config(db, enabled=False, send_time="09:40")  # không truyền → giữ nguyên
    assert get_telegram_daily_report_config(db)["admin_summary_time"] == "12:30"
    save_telegram_daily_report_config(db, enabled=True, send_time="09:40", admin_summary_time="")  # "" → về mặc định
    assert get_telegram_daily_report_config(db)["admin_summary_time"] == ""
    from app.services.app_settings import AppSettingsError
    for bad in ("25:00", "9:5", "abc", "12:60"):
        with pytest.raises(AppSettingsError):
            save_telegram_daily_report_config(db, enabled=True, send_time="09:40", admin_summary_time=bad)


def test_api_put_get_admin_summary_time(workspace):  # noqa: F811
    w = workspace
    url = "/api/v1/telegram/daily-report/config"
    r = w.client.put(url, json={"enabled": True, "send_time": "09:20", "admin_summary_time": "12:30"}, headers=headers(w.owner))
    assert r.status_code == 200 and r.json()["admin_summary_time"] == "12:30"
    assert w.client.get(url, headers=headers(w.owner)).json()["admin_summary_time"] == "12:30"
    r = w.client.put(url, json={"enabled": True, "send_time": "09:30"}, headers=headers(w.owner))  # bản UI cũ: không gửi trường
    assert r.json()["admin_summary_time"] == "12:30"
    r = w.client.put(url, json={"enabled": True, "send_time": "09:30", "admin_summary_time": ""}, headers=headers(w.owner))
    assert r.status_code == 200 and r.json()["admin_summary_time"] == ""
    bad = w.client.put(url, json={"enabled": True, "send_time": "09:30", "admin_summary_time": "24:00"}, headers=headers(w.owner))
    assert bad.status_code == 422


# --- chế độ mặc định (để trống): D-126 ---

def test_default_mode_sends_when_nothing_waiting_and_ignores_summary_time_logic(world):
    db, tg = world
    _cfg(db, "")
    add(db, "OKAY", "9401", {"OKAY T12": tab_rows(["20/12", "21/12"], spend=700000)})
    _ticks(db, tg, (9, 20))
    (msg,) = summaries(tg)
    assert "• OKAY: Tiêu: 700.000 đ" in msg["text"] and rows(db)[0].detail["trigger"] == "ALL_DONE"
    assert rows(db)[0].detail["scheduled_time"] is None


def test_default_mode_waits_until_1700_when_customers_still_waiting(world):
    db, tg = world
    _cfg(db, "")
    add(db, "STALE", "9402", {"STALE T12": stale_rows(["20/12"])})
    _ticks(db, tg, (9, 20), (12, 30), (16, 0))
    assert summaries(tg) == []
    _ticks(db, tg, (17, 0))
    assert len(summaries(tg)) == 1 and rows(db)[0].detail["trigger"] == "DAY_CLOSE"


# --- chế độ đặt giờ ---

def test_scheduled_mode_waits_for_time_even_when_nothing_waiting_then_sends_once(world):
    db, tg = world
    _cfg(db, "12:30")
    add(db, "OKAY", "9403", {"OKAY T12": tab_rows(["20/12", "21/12"], spend=700000)})
    _ticks(db, tg, (9, 20), (9, 50), (11, 0), (12, 29))
    assert summaries(tg) == [] and rows(db) == []           # waiting == 0 nhưng chưa tới giờ đã đặt
    requested = list(FakeSheets.requested)
    _ticks(db, tg, (12, 30))
    assert len(summaries(tg)) == 1
    assert rows(db)[0].entity_id == "2026-12-22" and rows(db)[0].detail["trigger"] == "SCHEDULED"
    assert rows(db)[0].detail["scheduled_time"] == "12:30"
    assert FakeSheets.requested == requested                 # dựng từ audit_log, không đọc lại Sheet
    _ticks(db, tg, (12, 31), (13, 0), (17, 0), (17, 30))
    assert len(summaries(tg)) == 1 and len(rows(db)) == 1


def test_scheduled_mode_sends_at_time_even_if_customers_still_waiting_and_ignores_1700(world):
    db, tg = world
    _cfg(db, "18:30")
    c = add(db, "STALE", "9404", {"STALE T12": stale_rows(["20/12"])})
    add(db, "OKAY", "9405", {"OKAY T12": tab_rows(["20/12", "21/12"], spend=100000)})
    _ticks(db, tg, (9, 20), (17, 0), (17, 30), (18, 29))
    assert summaries(tg) == []                               # qua 17:00 vẫn chờ giờ đã đặt
    _ticks(db, tg, (18, 30))
    (msg,) = summaries(tg)
    assert "• STALE: Lỗi cấu trúc Sheet" in msg["text"] and "Chưa xong: 1" in msg["text"]
    assert rows(db)[0].detail["still_waiting"] == 1
    _ticks(db, tg, (18, 31), (19, 0))
    assert len(summaries(tg)) == 1


def test_scheduled_time_before_first_run_sends_once_data_exists_and_never_without_customers(world):
    db, tg = world
    _cfg(db, "09:00")                                         # sớm hơn send_time 09:20
    now_early = datetime(2026, 12, 22, 9, 5, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    assert _send_admin_summary_if_due(db, tg, now_early) is False and summaries(tg) == []  # chưa có dữ liệu
    add(db, "OKAY", "9406", {"OKAY T12": tab_rows(["21/12"], spend=50000)})
    _ticks(db, tg, (9, 20))
    assert len(summaries(tg)) == 1 and rows(db)[0].detail["trigger"] == "SCHEDULED"
