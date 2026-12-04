"""Xem trước và gửi tay Báo cáo ngày / Nhắc nạp cho một khách hàng.

Người gọi (router) chịu trách nhiệm kiểm tra phạm vi khách hàng trước khi vào đây.
Người nhận luôn lấy từ bản ghi Customer, không bao giờ từ request.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Literal, Optional

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramAPIError, TelegramDeliveryPaused, _display_account_ids
from app.core.config import settings
from app.models.customer import Customer
from app.models.staff import StaffAuditLog, StaffUser
from app.services.app_settings import get_realtime_monitor_config, telegram_delivery_paused
from app.services.daily_customer_report import VN_TZ, build_customer_daily_report, format_customer_daily_report_html
from app.services.realtime_monitor import _customer_meta_drift_with_fee, build_topup_reminder_message
from app.services.telegram_bot import get_configured_telegram_connector

logger = logging.getLogger(__name__)

MessageType = Literal["daily_report", "topup_reminder"]
TYPE_LABELS = {"daily_report": "Báo cáo ngày", "topup_reminder": "Nhắc nạp tiền"}
ACTION_TYPE = "TELEGRAM_SEND"
COOLDOWN_SECONDS = 60
MAX_REPORT_AGE_DAYS = 62
# PENDING: đang gửi; UNKNOWN: hết thời gian chờ, tin có thể đã tới nên vẫn tính cooldown.
_COOLDOWN_STATUSES = ("PENDING", "SUCCESS", "UNKNOWN")


class MessageError(Exception):
    def __init__(self, status_code: int, detail: str, retry_after: Optional[int] = None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.retry_after = retry_after


def mask_chat_id(chat_id: str) -> str:
    return f"•••{chat_id[-4:]}" if len(chat_id) > 4 else "••••"


def _report_moment(report_date: Optional[date]) -> datetime:
    now = datetime.now(timezone.utc)
    if report_date is None:
        return now
    today = now.astimezone(VN_TZ).date()
    if report_date > today or (today - report_date).days > MAX_REPORT_AGE_DAYS:
        raise MessageError(422, f"Ngày báo cáo phải trong {MAX_REPORT_AGE_DAYS} ngày gần đây và không ở tương lai.")
    if report_date == today:
        return now
    return datetime.combine(report_date, time(12, 0), tzinfo=VN_TZ)


def _daily_report(db: Session, customer: Customer, report_date: Optional[date]) -> tuple[str, list[str]]:
    data = build_customer_daily_report(db, customer, now=_report_moment(report_date), sync_sheet=False)
    if data.get("sheet_error"):
        raise MessageError(409, f"{data['sheet_error']}. Chưa thể tạo báo cáo cho khách này.")
    if not data.get("sheet_url"):
        raise MessageError(409, "Khách chưa có link Sheet công khai (public_sheet_url) nên chưa gửi được báo cáo.")
    warnings = []
    if "#gid=" not in data["sheet_url"] and "?gid=" not in data["sheet_url"]:
        warnings.append("Link Sheet công khai không chỉ tới tab cụ thể (#gid=).")
    if "Chưa có số liệu" in (data["month_spend"], data["month_balance"]):
        warnings.append("Sheet chưa có đủ số liệu; tin sẽ ghi 'Chưa có số liệu'.")
    return format_customer_daily_report_html(data), warnings


def _topup_reminder(db: Session, customer: Customer) -> tuple[str, list[str]]:
    now = datetime.now(timezone.utc)
    data = build_customer_daily_report(db, customer, now=now, sync_sheet=False)
    try:
        balance = Decimal(str(data.get("month_balance_value")).strip())
    except InvalidOperation:
        balance = None
    if balance is None or not balance.is_finite():
        raise MessageError(409, data.get("sheet_error") or "Chưa đọc được số dư của khách từ Sheet.")
    pay_cfg = get_realtime_monitor_config(db)
    if not pay_cfg.get("usdt_trc20_address") and not pay_cfg.get("bank_account_number"):
        raise MessageError(409, "Admin chưa cấu hình tài khoản ngân hàng hoặc ví USDT TRC20 nhận tiền.")
    warnings = []
    if not pay_cfg.get("usdt_trc20_address"):
        warnings.append("Chưa cấu hình ví USDT TRC20; tin chỉ có thông tin ngân hàng.")
    if not pay_cfg.get("bank_account_number"):
        warnings.append("Chưa cấu hình số tài khoản ngân hàng; tin chỉ có ví USDT.")

    remaining = (balance - _customer_meta_drift_with_fee(db, customer, now)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    threshold = customer.budget_alert_threshold_vnd
    if remaining <= 0:
        title = "🚨 HẾT NGÂN SÁCH QUẢNG CÁO"
    elif threshold is not None and remaining <= Decimal(str(threshold)):
        title = "⚠️ SẮP HẾT NGÂN SÁCH QUẢNG CÁO"
    else:
        title = "🔔 NHẮC NẠP NGÂN SÁCH QUẢNG CÁO"
        warnings.append("Số dư còn lại chưa chạm ngưỡng cảnh báo của khách.")
    return build_topup_reminder_message(customer.name, title, remaining, pay_cfg), warnings


def build_preview(db: Session, customer: Customer, kind: MessageType, report_date: Optional[date]) -> dict[str, Any]:
    if not customer.is_active:
        raise MessageError(409, "Khách hàng đã ngừng hoạt động.")
    if kind == "daily_report":
        message, warnings = _daily_report(db, customer, report_date)
    else:
        message, warnings = _topup_reminder(db, customer)
    # Cùng phép biến đổi connector áp dụng khi gửi, để bản xem trước đúng nguyên văn.
    message = _display_account_ids(message)
    chat_id = (customer.telegram_chat_id or "").strip()
    return {
        "customer_id": customer.id,
        "customer_name": customer.name,
        "type": kind,
        "preview_text": message,
        "preview_digest": hashlib.sha256(message.encode("utf-8")).hexdigest(),
        "recipient": {
            "username": (customer.telegram_username or "").strip().lstrip("@") or None,
            "chat_id_masked": mask_chat_id(chat_id) if chat_id else None,
        },
        "connected": bool(chat_id),
        "warnings": warnings,
    }


def _reserve(db: Session, staff: StaffUser, customer: Customer, kind: MessageType) -> StaffAuditLog:
    """Giữ chỗ trong nhật ký trước khi gọi Telegram; khóa dòng khách để hai request không cùng lọt."""
    db.execute(update(Customer).where(Customer.id == customer.id).values(is_active=Customer.is_active))
    now = datetime.now(timezone.utc)
    target = f"customer:{customer.id}:{kind}"
    last = db.scalar(
        select(StaffAuditLog.created_at)
        .where(
            StaffAuditLog.action_type == ACTION_TYPE,
            StaffAuditLog.recipient_info == target,
            StaffAuditLog.status.in_(_COOLDOWN_STATUSES),
            StaffAuditLog.created_at > now - timedelta(seconds=COOLDOWN_SECONDS),
        )
        .order_by(StaffAuditLog.created_at.desc())
        .limit(1)
    )
    if last is not None:
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        wait = max(1, COOLDOWN_SECONDS - int((now - last).total_seconds()))
        db.rollback()
        raise MessageError(429, f"Tin loại này vừa được gửi cho khách. Thử lại sau {wait} giây.", retry_after=wait)
    entry = StaffAuditLog(
        staff_id=staff.id,
        username=staff.username,
        role=staff.role,
        action_type=ACTION_TYPE,
        recipient_info=target,
        status="PENDING",
        detail=(
            f"{TYPE_LABELS[kind]} cho khách #{customer.id} {customer.name} "
            f"(type={kind}, staff_id={staff.id})"
        ),
        created_at=now,
    )
    db.add(entry)
    db.commit()
    return entry


def send_message(
    db: Session,
    staff: StaffUser,
    customer: Customer,
    kind: MessageType,
    report_date: Optional[date],
    expected_digest: Optional[str] = None,
) -> dict[str, Any]:
    preview = build_preview(db, customer, kind, report_date)
    chat_id = (customer.telegram_chat_id or "").strip()
    if not chat_id:
        raise MessageError(409, "Khách hàng chưa liên kết Telegram.")
    if expected_digest and expected_digest != preview["preview_digest"]:
        raise MessageError(409, "Số liệu đã thay đổi sau khi xem trước. Hãy bấm Xem trước lại.")
    if telegram_delivery_paused(db):
        raise MessageError(409, "Đang tạm ngưng gửi tin nhắn Telegram.")
    connector = get_configured_telegram_connector(db)
    if connector.mode == "mock" and settings.app_env != "local":
        raise MessageError(503, "Bot Telegram chưa được cấu hình token nên không gửi được.")

    entry = _reserve(db, staff, customer, kind)
    failure: Optional[MessageError] = None
    try:
        connector.send_message(chat_id, preview["preview_text"], parse_mode="HTML")
        entry.status = "SUCCESS"
    except httpx.TimeoutException:
        entry.status = "UNKNOWN"
        failure = MessageError(504, "Telegram không phản hồi kịp; tin có thể đã được gửi. Kiểm tra trước khi gửi lại.")
    except (TelegramAPIError, TelegramDeliveryPaused, httpx.HTTPError) as exc:
        entry.status = "FAILED"
        # Không đưa chuỗi lỗi httpx ra ngoài: URL của nó chứa bot token.
        logger.warning("Gửi Telegram thất bại cho khách %s: %s", customer.id, type(exc).__name__)
        failure = MessageError(502, "Telegram từ chối hoặc không nhận được tin. Thử lại sau.")
    db.commit()
    if failure:
        raise failure
    return {
        "success": True,
        "customer_id": customer.id,
        "type": kind,
        "status": entry.status,
        "sent_at": datetime.now(timezone.utc).isoformat(),
        "mode": connector.mode,
    }
