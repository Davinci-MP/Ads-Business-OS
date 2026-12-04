"""Theo dõi thành viên nhóm công ty: ghi nhận và phát hiện đổi username (nhắc đồng bộ ở telegram_sync).

Bot API không liệt kê được thành viên: chỉ biết người đã nhắn tin hoặc có sự kiện chat_member
(bot phải là quản trị viên nhóm). Người đã biết được làm mới bằng getChatMember.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.connectors.meta import decrypt_token_if_encrypted
from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.db import SessionLocal
from app.models.app_setting import AppSetting
from app.models.customer import Customer, get_customer_telegram_contacts
from app.models.finance import AuditLog, TelegramOutbox
from app.models.team import Team
from app.models.telegram import TelegramBotConfig, TelegramGroupMember, TelegramGroupMemberSnapshot
from app.services.app_settings import _decrypt, _encrypt

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CONFIG_KEY = "TELEGRAM_GROUP_WATCH"
REFRESH_LIMIT_PER_GROUP = 300
_CHANGE_ACTION = "TELEGRAM_USERNAME_CHANGED"


# ---------------------------------------------------------------- cấu hình

def get_config(db: Session) -> list[dict[str, Any]]:
    token = db.scalar(select(AppSetting.encrypted_value).where(AppSetting.key == CONFIG_KEY))
    if token is None:
        return []
    try:
        return list(json.loads(_decrypt(token)).get("groups") or [])
    except Exception:  # noqa: BLE001 - cấu hình hỏng thì coi như chưa theo dõi nhóm nào
        logger.warning("Không đọc được cấu hình theo dõi nhóm", exc_info=True)
        return []


def save_config(db: Session, groups: list[dict[str, Any]]) -> None:
    unique = {g["group_chat_id"]: g for g in groups}
    token = _encrypt(json.dumps({"groups": list(unique.values())}, ensure_ascii=False))
    row = db.get(AppSetting, CONFIG_KEY)
    if row is None:
        db.add(AppSetting(key=CONFIG_KEY, encrypted_value=token, updated_by="admin"))
    else:
        row.encrypted_value = token
    db.flush()


def describe(db: Session) -> dict[str, Any]:
    groups = get_config(db)
    counts: dict[str, int] = {}
    for member in db.scalars(select(TelegramGroupMember).where(TelegramGroupMember.is_member.is_(True))):
        counts[member.group_chat_id] = counts.get(member.group_chat_id, 0) + 1
    watched = {g["group_chat_id"] for g in groups}
    suggestions = [
        {"group_chat_id": t.group_chat_id, "title": t.name}
        for t in db.scalars(select(Team).where(Team.is_active.is_(True), Team.group_chat_id.isnot(None)))
        if t.group_chat_id not in watched
    ]
    return {
        "groups": [{**g, "known_members": counts.get(g["group_chat_id"], 0)} for g in groups],
        "suggestions": suggestions,
    }


def refresh_webhook(db: Session) -> Optional[str]:
    """Đăng ký lại webhook để Telegram bắt đầu gửi chat_member. None nếu đang dùng polling/chưa có webhook."""
    cfg = db.scalar(
        select(TelegramBotConfig).where(TelegramBotConfig.is_active.is_(True))
        .order_by(desc(TelegramBotConfig.id)).limit(1)
    )
    if cfg is None or not cfg.webhook_url:
        return None
    from app.services.telegram_bot import get_configured_telegram_connector

    secret = cfg.encrypted_webhook_secret
    secret = (decrypt_token_if_encrypted(secret) or secret) if secret else settings.telegram_webhook_secret
    try:
        get_configured_telegram_connector(db).set_webhook(cfg.webhook_url, secret_token=secret or None)
    except Exception as exc:  # noqa: BLE001 - chuỗi lỗi có thể chứa token
        logger.warning("Không đăng ký lại được webhook: %s", type(exc).__name__)
        return "Chưa đăng ký lại được webhook; hãy lưu lại cấu hình Bot để nhận sự kiện thành viên."
    return "Đã đăng ký lại webhook để nhận sự kiện thành viên."


# ---------------------------------------------------------------- ghi nhận

def _full_name(user: dict[str, Any]) -> str:
    return " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))[:255]


def _upsert(db: Session, group_id: str, user: dict[str, Any], is_member: bool) -> None:
    if not user or user.get("is_bot") or user.get("id") is None:
        return
    user_id = str(user["id"])
    row = db.scalar(select(TelegramGroupMember).where(
        TelegramGroupMember.group_chat_id == group_id, TelegramGroupMember.telegram_user_id == user_id))
    if row is None:
        row = TelegramGroupMember(group_chat_id=group_id, telegram_user_id=user_id)
        db.add(row)
    row.username = user.get("username") or None
    row.full_name = _full_name(user)
    row.is_member = is_member
    row.last_seen_at = datetime.now(timezone.utc)
    db.flush()


def linked_group_titles(db: Session) -> dict[str, str]:
    """{group_chat_id: tên khách} của các nhóm đã gắn khách."""
    rows = db.execute(select(Customer.group_chat_id, Customer.name).where(
        Customer.is_active.is_(True), Customer.group_chat_id.isnot(None)))
    return {gid.strip(): name for gid, name in rows if gid and gid.strip()}


def record_update(db: Session, update: dict[str, Any], connector: Optional[TelegramBotConnector] = None) -> None:
    """Nghe ngầm: ghi thành viên của nhóm đang theo dõi hoặc đã gắn khách. Không gửi, không xoá gì.

    Có connector thì bỏ qua Admin/nhân viên/whitelist. Lỗi ở đây không được chặn bot.
    """
    callback = update.get("callback_query") or {}
    event = update.get("chat_member") or update.get("message") or update.get("edited_message")
    if not event and callback:
        event = {"chat": (callback.get("message") or {}).get("chat"), "from": callback.get("from")}
    if not event:
        return
    chat = event.get("chat") or {}
    if chat.get("type") not in ("group", "supergroup"):
        return
    try:
        group_id = str(chat.get("id"))
        if group_id not in {g["group_chat_id"] for g in get_config(db)} | set(linked_group_titles(db)):
            return
        if "chat_member" in update:
            new = event.get("new_chat_member") or {}
            present = new.get("status") not in ("left", "kicked") and new.get("is_member", True)
            _upsert(db, group_id, new.get("user") or {}, present)
        else:
            from app.services.telegram_groups import is_admin_or_staff

            for user in [event.get("from") or {}, *(event.get("new_chat_members") or [])]:
                if connector is None or not is_admin_or_staff(db, connector, str(user.get("id") or "")):
                    _upsert(db, group_id, user, True)
            if event.get("left_chat_member"):
                _upsert(db, group_id, event["left_chat_member"], False)
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("Không ghi nhận được thành viên nhóm", exc_info=True)


# ---------------------------------------------------------------- đối chiếu

def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFD", (value or "").replace("đ", "d").replace("Đ", "D"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _match_by_name(customers: list[Customer], member: TelegramGroupMember) -> Optional[Customer]:
    """Đúng một khách có tên (≥3 ký tự) nằm trọn từ trong họ tên, hoặc trùng username."""
    full_name, username = f" {_normalize(member.full_name)} ", _normalize(member.username or "")
    found = []
    for customer in customers:
        name = _normalize(customer.name)
        if len(name) >= 3 and (f" {name} " in full_name or name == username):
            found.append(customer)
    return found[0] if len(found) == 1 else None


def _notify_admin(db: Session, connector: TelegramBotConnector, message: str) -> None:
    try:
        connector.send_admin_message(message)
    except Exception as exc:  # noqa: BLE001
        db.add(TelegramOutbox(message=message, last_error=type(exc).__name__))


def _customer_for(
    customers: list[Customer], member: TelegramGroupMember, old_username: Optional[str]
) -> Optional[Customer]:
    names = {u.lower() for u in (old_username, member.username) if u}
    for customer in customers:
        for contact in get_customer_telegram_contacts(customer):
            if contact["chat_id"] == member.telegram_user_id or contact["username"].lower() in names:
                return customer
    return _match_by_name(customers, member)


def _active_members(db: Session, group_id: str) -> list[TelegramGroupMember]:
    return list(db.scalars(select(TelegramGroupMember).where(
        TelegramGroupMember.group_chat_id == group_id, TelegramGroupMember.is_member.is_(True)
    ).order_by(TelegramGroupMember.id)))


def _refresh_members(db: Session, connector: TelegramBotConnector, group_id: str) -> None:
    for row in _active_members(db, group_id)[:REFRESH_LIMIT_PER_GROUP]:
        info = connector.get_chat_member(group_id, row.telegram_user_id)
        if not info:
            continue
        user = info.get("user") or {}
        row.username = user.get("username") or None
        row.full_name = _full_name(user)
        row.is_member = info.get("status") not in ("left", "kicked")
        time.sleep(0.05)  # giữ dưới giới hạn tần suất của Bot API
    db.flush()


def _snapshot_and_compare(
    db: Session, connector: TelegramBotConnector, group: dict[str, Any], members: list[TelegramGroupMember],
    customers: list[Customer], now: datetime,
) -> int:
    today = now.astimezone(VN_TZ).date()
    group_id, changes = group["group_chat_id"], 0
    for member in members:
        base = select(TelegramGroupMemberSnapshot).where(
            TelegramGroupMemberSnapshot.group_chat_id == group_id,
            TelegramGroupMemberSnapshot.telegram_user_id == member.telegram_user_id)
        previous = db.scalar(base.where(TelegramGroupMemberSnapshot.snapshot_date < today)
                             .order_by(desc(TelegramGroupMemberSnapshot.snapshot_date)).limit(1))
        current = db.scalar(base.where(TelegramGroupMemberSnapshot.snapshot_date == today))
        if current is None:
            current = TelegramGroupMemberSnapshot(
                snapshot_date=today, group_chat_id=group_id, telegram_user_id=member.telegram_user_id)
            db.add(current)
        current.username, current.full_name = member.username, member.full_name
        db.flush()
        if previous is None or (previous.username or "").lower() == (member.username or "").lower():
            continue
        # Một thay đổi chỉ báo một lần, dù job chạy lại hay admin bấm kiểm tra tay.
        entity = f"{member.telegram_user_id}:{previous.snapshot_date}:{(member.username or '-').lower()}"[:64]
        if db.scalar(select(AuditLog.id).where(
            AuditLog.action == _CHANGE_ACTION, AuditLog.entity_type == group_id, AuditLog.entity_id == entity
        ).limit(1)):
            continue
        customer = _customer_for(customers, member, previous.username)
        old = f"@{previous.username}" if previous.username else "(chưa có)"
        new = f"@{member.username}" if member.username else "(đã bỏ)"
        _notify_admin(db, connector, (
            "🔁 <b>Thành viên đổi @username</b>\n"
            f"• Khách: <b>{html.escape(customer.name if customer else 'Chưa xác định')}</b>"
            f" (tên Telegram: {html.escape(member.full_name or '—')})\n"
            f"• Telegram ID: <code>{html.escape(member.telegram_user_id)}</code>\n"
            f"• Username: {html.escape(old)} → {html.escape(new)}\n"
            f"• Nhóm: {html.escape(group.get('title') or group_id)}"
        ))
        db.add(AuditLog(actor="telegram_group_watch", action=_CHANGE_ACTION, entity_type=group_id,
                        entity_id=entity, detail={"old": previous.username, "new": member.username}))
        db.flush()
        changes += 1
    return changes


def run_group_watch(
    db: Session, *, connector: Optional[TelegramBotConnector] = None, now: Optional[datetime] = None
) -> dict[str, Any]:
    from app.services.telegram_bot import get_configured_telegram_connector
    from app.services.telegram_sync import label, unsynced_members

    groups = get_config(db)
    if not groups:
        return {"groups": [], "message": "Chưa cấu hình nhóm nào để theo dõi."}
    connector = connector or get_configured_telegram_connector(db)
    now = now or datetime.now(timezone.utc)
    customers = list(db.scalars(select(Customer).where(Customer.is_active.is_(True))))
    results = []
    for group in groups:
        group_id = group["group_chat_id"]
        _refresh_members(db, connector, group_id)
        members = _active_members(db, group_id)
        changes = _snapshot_and_compare(db, connector, group, members, customers, now)
        pending = [label(m) for m in unsynced_members(db, connector, [group_id])]
        db.commit()
        results.append({
            "group_chat_id": group_id,
            "title": group.get("title") or group_id,
            "members": len(members),
            "username_changes": changes,
            "need_linking": pending,
        })
    return {"groups": results}


def format_check_summary(result: dict[str, Any]) -> str:
    if not result["groups"]:
        return f"ℹ️ {html.escape(result.get('message') or 'Không có nhóm nào.')}"
    lines = ["👥 <b>KIỂM TRA THÀNH VIÊN NHÓM</b>"]
    for group in result["groups"]:
        pending = ", ".join(html.escape(u) for u in group["need_linking"][:15]) or "không có"
        lines.append(
            f"\n<b>{html.escape(group['title'])}</b>: {group['members']} thành viên đã biết"
            f" · {group['username_changes']} đổi username\n• Chưa đồng bộ ({len(group['need_linking'])}): {pending}"
        )
    return "\n".join(lines)


def run_group_watch_job() -> dict[str, Any]:
    with SessionLocal() as db:
        return run_group_watch(db)
