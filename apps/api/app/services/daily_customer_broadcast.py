"""Task tự động gửi tin nhắn thông báo/khuyến mãi/chúc mừng hàng ngày tới khách hàng qua Telegram."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, TelegramDeliveryPaused
from app.db import SessionLocal
from app.models.customer import Customer
from app.models.finance import AuditLog, TelegramOutbox
from app.services.app_settings import get_daily_broadcast_config, telegram_delivery_paused
from app.services.telegram_bot import get_configured_telegram_connector

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
DAILY_BROADCAST_AUDIT_ACTION = "telegram_daily_customer_broadcast"


def _already_sent_today(session: Session, report_date: str, customer_id: int) -> bool:
    key = f"{report_date}:{customer_id}"
    return (
        session.scalar(
            select(AuditLog.id).where(
                AuditLog.action == DAILY_BROADCAST_AUDIT_ACTION,
                AuditLog.entity_type == "customer",
                AuditLog.entity_id == key,
            ).limit(1)
        )
        is not None
    )


def _format_broadcast_html(message_type: str, template: str, customer_name: str) -> str:
    rendered = template.replace("{customer_name}", customer_name)
    badge = {
        "Nhắc nhở": "🔔",
        "Chúc mừng": "🎉",
        "Khuyến mãi": "🎁",
        "Thông báo": "📢",
    }.get(message_type, "📢")
    return f"{badge} <b>[{html.escape(message_type.upper())}]</b>\n\n{html.escape(rendered)}"


def run_daily_customer_broadcast_job(
    session: Optional[Session] = None,
    *,
    notifier: Optional[TelegramBotConnector] = None,
    now: Optional[datetime] = None,
    force: bool = False,
    dry_run: bool = False,
    target_customer_id: Optional[int] = None,
) -> dict[str, Any]:
    """Gửi tin nhắn tự động hàng ngày theo khung giờ VN, chống gửi trùng theo (ngày VN, customer_id)."""
    own_session = session is None
    session = session or SessionLocal()
    try:
        if not force and telegram_delivery_paused(session):
            return {"status": "paused", "sent": 0}

        cfg = get_daily_broadcast_config(session)
        if not force and not cfg.get("enabled"):
            return {"status": "disabled", "sent": 0}

        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        vn_now = current.astimezone(VN_TZ)
        vn_date = vn_now.date().isoformat()
        vn_hhmm = vn_now.strftime("%H:%M")

        if not force and vn_hhmm < cfg.get("send_time", "09:00"):
            return {"status": "waiting_schedule", "vn_time": vn_hhmm, "send_time": cfg.get("send_time")}

        query = select(Customer).where(
            Customer.is_active.is_(True),
            Customer.telegram_chat_id.isnot(None),
        ).order_by(Customer.id)
        if target_customer_id is not None:
            query = query.where(Customer.id == target_customer_id)
        elif cfg.get("recipient_mode") == "selected":
            cids = cfg.get("customer_ids") or []
            if not cids:
                return {"status": "completed", "eligible": 0, "sent": 0, "queued_outbox": 0, "skipped": 0}
            query = query.where(Customer.id.in_(cids))

        recipients = [
            c for c in session.scalars(query).all()
            if (c.telegram_chat_id or "").strip()
        ]

        notifier = notifier or get_configured_telegram_connector(session)
        sent = 0
        queued_outbox = 0
        skipped = 0
        preview_items: list[dict[str, Any]] = []

        for cust in recipients:
            if not dry_run and not force and _already_sent_today(session, vn_date, cust.id):
                skipped += 1
                continue

            html_msg = _format_broadcast_html(
                cfg.get("message_type", "Thông báo"),
                cfg.get("message_template", ""),
                cust.name,
            )
            if dry_run:
                preview_items.append({"customer_id": cust.id, "customer_name": cust.name, "html": html_msg})
                continue

            cid = (cust.telegram_chat_id or "").strip()
            try:
                notifier.send_message(cid, html_msg)
                sent += 1
            except (TelegramAPIError, TelegramDeliveryPaused) as exc:
                session.add(TelegramOutbox(chat_id=cid, message=html_msg, last_error=f"{type(exc).__name__}: {exc}"))
                queued_outbox += 1

            if not force:
                session.add(
                    AuditLog(
                        actor="daily_customer_broadcast_job",
                        action=DAILY_BROADCAST_AUDIT_ACTION,
                        entity_type="customer",
                        entity_id=f"{vn_date}:{cust.id}",
                        detail={"message_type": cfg.get("message_type"), "vn_date": vn_date},
                    )
                )

        if not dry_run:
            session.commit()
        return {
            "status": "dry_run" if dry_run else "completed",
            "report_date": vn_date,
            "eligible": len(recipients),
            "sent": sent,
            "queued_outbox": queued_outbox,
            "skipped": skipped,
            "previews": preview_items if dry_run else [],
        }
    finally:
        if own_session:
            session.close()
