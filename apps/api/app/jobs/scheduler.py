"""Scheduler S4 — APScheduler cron theo Asia/Ho_Chi_Minh.

- Job hằng giờ: đồng bộ chi tiêu tích lũy + phát hiện campaign mới theo D-026 +
  poll campaign cũ/đã dừng để bắt tiền trôi (D-023).
- Job riêng 09:00 VN hằng ngày: checkpoint (D-029). Ghi MỘT lần mỗi campaign/kỳ;
  chạy lỗi/trễ ngoài cửa sổ → MISSED_CHECKPOINT, không giả snapshot. 09:00 hai job
  cùng chạy → đúng MỘT lượt fetch Meta (D-030).
- KHÔNG fallback live→mock khi Meta lỗi.
- KHÔNG ghi Google Sheets thật — scheduler chỉ chạy meta sync.
- Tắt bằng env ADSOS_SCHEDULER_ENABLED=0. Nhiều uvicorn worker → chỉ 1 worker chạy
  scheduler nhờ port-lock (ADSOS_SCHEDULER_LOCK_PORT, D-030).
"""

from __future__ import annotations

import socket

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.core.config import settings

VN_TZ = "Asia/Ho_Chi_Minh"

_lock_socket: socket.socket | None = None
_running_scheduler: BackgroundScheduler | None = None


def acquire_scheduler_port_lock(port: int) -> socket.socket | None:
    """Port-lock để nhiều uvicorn worker không chạy scheduler song song (D-030)."""
    global _lock_socket
    if _lock_socket is not None:
        return _lock_socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))  # không SO_REUSEADDR — bind trùng phải fail
        _lock_socket = sock
        return sock
    except OSError:
        sock.close()
        return None


def build_scheduler() -> BackgroundScheduler:
    from app.services.telegram_bm_shares import run_group_share_notifications
    from app.services.bm_shares import run_pending_shares
    from app.jobs.asset_sync import scheduled_asset_sync
    from app.jobs.meta_sync_job import checkpoint_9h_job, meta_sync_job, realtime_campaign_monitor_job
    from app.jobs.meta_risk_job import meta_risk_job
    from app.jobs.prepaid_job import prepaid_billing_job
    from app.jobs.token_keepalive import auto_verify_via_tokens
    from app.services.daily_customer_broadcast import run_daily_customer_broadcast_job
    from app.services.daily_customer_report import run_daily_customer_report_job, run_daily_report_retry_tick
    from app.services.telegram_daily_report_actions import run_staff_reminder_job
    from app.services.telegram_group_watch import run_group_watch_job
    from app.services.telegram_bill_ai import run_bill_scan_job
    from app.services.telegram_sync import run_sync_reminder_job

    scheduler = BackgroundScheduler(timezone=VN_TZ)
    scheduler.add_job(run_group_share_notifications, "interval", minutes=1, id="telegram_bm_share_notifications",
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(run_pending_shares, "interval", minutes=2, id="bm_share_accept_sync",
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(run_bill_scan_job, "interval", minutes=2, id="telegram_group_bill_scan",
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(prepaid_billing_job, "interval", minutes=1, id="prepaid_billing",
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(
        run_daily_customer_report_job,
        "interval",
        minutes=1,
        id="daily_customer_telegram_report",
        kwargs={"sync_sheet": True},
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    # D-125: gửi bù TỰ THEO send_time (khe send_time+30', +60', … đến 17:00 VN, mỗi 30 phút). Tick mỗi phút; job tự tính khe và
    # ghi AuditLog/log mỗi lượt → không phụ thuộc cron cứng, lỡ vài phút vẫn bù (misfire_grace_time rộng).
    scheduler.add_job(
        run_daily_report_retry_tick,
        "interval",
        minutes=1,
        id="daily_customer_report_retry",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        replace_existing=True,
    )
    scheduler.add_job(run_staff_reminder_job, "interval", minutes=1, id="daily_report_staff_reminder",
                      max_instances=1, coalesce=True, replace_existing=True)  # D-132
    scheduler.add_job(
        run_daily_customer_broadcast_job,
        "interval",
        minutes=1,
        id="daily_customer_broadcast",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(meta_risk_job, "interval", minutes=5, id="meta_risk_monitor",
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(realtime_campaign_monitor_job, "interval", minutes=5, id="realtime_campaign_monitor",
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(
        auto_verify_via_tokens,
        "interval",
        hours=max(1, settings.via_token_keepalive_interval_hours),
        id="via_token_keepalive",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        scheduled_asset_sync,
        "interval",
        hours=max(1, settings.via_asset_sync_interval_hours),
        id="via_asset_sync",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        meta_sync_job,
        CronTrigger(hour="*", minute=0, timezone=VN_TZ),
        id="meta_sync_hourly",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        checkpoint_9h_job,
        CronTrigger(hour=9, minute=0, timezone=VN_TZ),
        id="checkpoint_9h",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        run_group_watch_job,
        CronTrigger(hour=9, minute=15, timezone=VN_TZ),
        id="telegram_group_watch",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(run_sync_reminder_job, "interval", minutes=1, id="telegram_sync_reminder",
                      max_instances=1, coalesce=True, replace_existing=True)
    scheduler.add_job(
        run_internal_sheet_daily_backup_job,
        CronTrigger(hour=23, minute=50, timezone=VN_TZ),
        id="internal_sheet_daily_backup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    return scheduler


def run_internal_sheet_daily_backup_job() -> None:
    """Chạy tự động backup chi tiêu Meta lên Sheet Nội bộ cuối ngày nếu đã bật công tắc."""
    from app.db import SessionLocal
    from app.services.spend_reconciliation import (
        backup_customer_spend_to_internal_sheet,
        get_internal_backup_settings,
    )

    with SessionLocal() as db:
        cfg = get_internal_backup_settings(db)
        if not cfg.get("enabled"):
            return
        backup_customer_spend_to_internal_sheet(db, dry_run=False, actor="scheduler_daily_backup")
        db.commit()


def reschedule_realtime_monitor_job(interval_minutes: int) -> bool:
    """Cập nhật lại chu kỳ Cron giám sát realtime ngay lập tức không cần restart."""
    if _running_scheduler is None:
        return False
    job = _running_scheduler.get_job("realtime_campaign_monitor")
    if job is None:
        return False
    _running_scheduler.reschedule_job(
        "realtime_campaign_monitor",
        trigger="interval",
        minutes=max(1, int(interval_minutes)),
    )
    return True


def start_scheduler(port_lock: bool = True) -> BackgroundScheduler | None:
    global _running_scheduler
    if _running_scheduler is not None:
        return None  # scheduler đã chạy trong process này — không start lần hai
    if not settings.scheduler_enabled:
        return None
    if port_lock and acquire_scheduler_port_lock(settings.scheduler_lock_port) is None:
        # worker khác đang giữ lock → worker này không chạy scheduler (D-030)
        return None
    _running_scheduler = build_scheduler()
    _running_scheduler.start()
    return _running_scheduler


def stop_scheduler() -> None:
    global _running_scheduler, _lock_socket
    if _running_scheduler is not None:
        _running_scheduler.shutdown(wait=False)
        _running_scheduler = None
    if _lock_socket is not None:
        try:
            _lock_socket.close()
        except OSError:
            pass
        _lock_socket = None
