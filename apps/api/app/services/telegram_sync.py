"""Đồng bộ Telegram ID: chào người mới, nút "Gửi cho Admin", nhắc lần lượt từng người.

Nút đồng bộ chỉ báo cho Admin, không tự gắn tài khoản vào khách hàng hay nhân viên.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update as sql_update
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramBotConnector, TelegramDeliveryPaused
from app.core.config import settings
from app.db import SessionLocal
from app.models.customer import Customer, get_customer_telegram_contacts
from app.models.finance import AuditLog
from app.models.staff import StaffMember
from app.models.telegram import TelegramGroupMember, TelegramPendingDeletion
from app.services.app_settings import telegram_delivery_paused
from app.services.telegram_binding import BOUND_ACTION, IGNORED_ACTION, SYNC_ACTION, _active_customers, request_markup, suggest_customer
from app.services.telegram_groups import delete_expired_menus
from app.services.telegram_group_watch import get_config, linked_group_titles

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
REMIND_INTERVAL = timedelta(minutes=15)  # giữa hai lần nhắc, tính chung mọi nhóm
REMIND_COOLDOWN = timedelta(hours=24)  # cho cùng một người
AUTO_DELETE_AFTER = timedelta(minutes=1)  # tin nhắc trong nhóm tự xoá sau 1 phút
ACTIVE_HOURS = range(8, 21)  # 08:00–20:59 giờ VN
SYNC_CALLBACK = "sync_admin"
SYNC_BUTTON_ROW = [{"text": "📤 Gửi cho Admin (Đồng bộ hệ thống)", "callback_data": SYNC_CALLBACK}]
SYNC_MARKUP = {"inline_keyboard": [SYNC_BUTTON_ROW]}


# ---------------------------------------------------------------- ai còn chưa đồng bộ

def _synced_filter(db: Session, connector: TelegramBotConnector, *, include_requests: bool = True) -> tuple[set[str], set[str]]:
    """(Telegram ID, username) đã gắn hệ thống, là nội bộ, hoặc đã bấm gửi đồng bộ."""
    ids = {str(connector.admin_chat_id or ""), *map(str, connector.allowed_chat_ids or [])}
    ids |= {(m.telegram_chat_id or "").strip() for m in db.scalars(select(StaffMember))}
    if include_requests:
        ids |= set(db.scalars(select(AuditLog.entity_id).where(AuditLog.action == SYNC_ACTION)))
    usernames: set[str] = set()
    for customer in db.scalars(select(Customer).where(Customer.is_active.is_(True))):
        for contact in get_customer_telegram_contacts(customer):
            ids.add(contact["chat_id"])
            usernames.add(contact["username"].lower())
    usernames.discard("")  # contact thiếu username không được khớp với thành viên thiếu username
    ids.discard("")
    return ids, usernames


def _is_synced(member: TelegramGroupMember, ids: set[str], usernames: set[str]) -> bool:
    return member.telegram_user_id in ids or (member.username or "").lower() in usernames


def unsynced_members(db: Session, connector: TelegramBotConnector, group_ids: list[str]) -> list[TelegramGroupMember]:
    """Mỗi người một dòng; người chưa từng được nhắc đứng đầu, sau đó người bị nhắc lâu nhất."""
    ids, usernames = _synced_filter(db, connector)
    rows = db.scalars(select(TelegramGroupMember).where(
        TelegramGroupMember.group_chat_id.in_(group_ids), TelegramGroupMember.is_member.is_(True)
    ).order_by(TelegramGroupMember.id))
    unique: dict[str, TelegramGroupMember] = {}
    for member in rows:
        if not _is_synced(member, ids, usernames):
            unique.setdefault(member.telegram_user_id, member)
    never = datetime.min.replace(tzinfo=timezone.utc)
    last = _last_reminded(db)
    return sorted(unique.values(), key=lambda m: (last.get(m.telegram_user_id, never), m.id))


def _last_reminded(db: Session) -> dict[str, datetime]:
    latest: dict[str, datetime] = {}
    for member in db.scalars(select(TelegramGroupMember).where(TelegramGroupMember.last_reminded_at.isnot(None))):
        previous = latest.get(member.telegram_user_id)
        if previous is None or member.last_reminded_at > previous:
            latest[member.telegram_user_id] = member.last_reminded_at
    return latest


def label(member: TelegramGroupMember) -> str:
    return f"@{member.username}" if member.username else (member.full_name or member.telegram_user_id)


def _mention(member: TelegramGroupMember) -> str:
    if member.username:
        return f"@{html.escape(member.username)}"
    name = html.escape(member.full_name or "bạn")
    return f'<a href="tg://user?id={int(member.telegram_user_id)}">{name}</a>'


def format_unsynced(db: Session, connector: TelegramBotConnector, limit: int = 40) -> str:
    group_ids = [g["group_chat_id"] for g in get_config(db)] + list(linked_group_titles(db))
    members = unsynced_members(db, connector, group_ids)
    if not members:
        return "✅ Không còn thành viên nào (bot đã biết) chưa đồng bộ."
    members.sort(key=lambda m: m.id)
    lines = [f"📊 <b>CHƯA ĐỒNG BỘ: {len(members)} người</b>"]
    lines += [
        f"{index}. {html.escape(m.full_name or '—')} | {html.escape('@' + m.username if m.username else 'không username')}"
        f" | <code>{html.escape(m.telegram_user_id)}</code>"
        for index, m in enumerate(members[:limit], start=1)
    ]
    if len(members) > limit:
        lines.append(f"… và {len(members) - limit} người nữa.")
    return "\n".join(lines)


def list_unsynced(db: Session, connector: TelegramBotConnector) -> dict[str, Any]:
    """Hàng đợi /unsynced cộng yêu cầu /myid chưa được duyệt, mỗi ID một dòng."""
    titles = linked_group_titles(db)
    titles.update({g["group_chat_id"]: g.get("title") or g["group_chat_id"] for g in get_config(db)})
    members: dict[str, list[TelegramGroupMember]] = {}
    for member in db.scalars(select(TelegramGroupMember).where(TelegramGroupMember.is_member.is_(True))
                             .order_by(TelegramGroupMember.last_seen_at.desc())):
        members.setdefault(member.telegram_user_id, []).append(member)
    requests, resolved, reminders = {}, {}, {}
    for event in db.scalars(select(AuditLog).where(AuditLog.action.in_(
        [SYNC_ACTION, BOUND_ACTION, IGNORED_ACTION, "TELEGRAM_SYNC_REMINDER"])).order_by(AuditLog.id)):
        detail = event.detail or {}
        if event.action == SYNC_ACTION and "username" in detail:
            requests[event.entity_id] = event
        elif event.action in (BOUND_ACTION, IGNORED_ACTION):
            uid = detail.get("telegram_user_id") if event.action == BOUND_ACTION else event.entity_id
            resolved[uid] = event.id
        elif event.action == "TELEGRAM_SYNC_REMINDER":
            reminders[event.entity_id] = reminders.get(event.entity_id, 0) + 1
    ids, _ = _synced_filter(db, connector, include_requests=False)
    pending = {uid: r for uid, r in requests.items() if resolved.get(uid, 0) < r.id
               and uid not in ids}
    queued = {m.telegram_user_id: m for m in unsynced_members(db, connector, list(titles))}
    last = _last_reminded(db)
    customers = _active_customers(db)
    items = []
    for uid in [*pending, *queued]:
        request = pending.get(uid)
        observed = members.get(uid, [])
        member = observed[0] if observed else None
        detail = (request.detail or {}) if request else {}
        latest_member = member is not None and (request is None or member.last_seen_at > request.created_at)
        username = (member.username if latest_member else detail.get("username")) or None
        name = (member.full_name if latest_member else detail.get("full_name")) or (member.full_name if member else "") or uid
        group_ids = [m.group_chat_id for m in observed if m.group_chat_id in titles]
        group_id = next(iter(group_ids), None)
        suggested, _ = suggest_customer(db, user_id=uid, username=username or "", full_name=name,
                                         group_ids=group_ids, include_linked=True, customers=customers)
        items.append({
            "tg_user_id": uid, "tg_username": username, "full_name": name,
            "source_group_id": group_id, "source_group_title": titles.get(group_id),
            "status": "pending_approval" if request else "queued",
            "remind_count": reminders.get(uid, 1 if uid in last else 0), "last_reminded_at": last.get(uid),
            "suggested_customer_id": suggested.id if suggested else None,
            "suggested_customer_name": suggested.name if suggested else None,
        })
    return {"items": items}


# ---------------------------------------------------------------- khách bấm "Gửi cho Admin"

def request_sync(db: Session, connector: TelegramBotConnector, from_user: dict[str, Any]) -> tuple[bool, str]:
    user_id = str(from_user.get("id"))
    since = datetime.now(timezone.utc) - REMIND_COOLDOWN
    if db.scalar(select(AuditLog.id).where(
        AuditLog.action == SYNC_ACTION, AuditLog.entity_id == user_id, AuditLog.created_at >= since
    ).limit(1)):
        return False, "ℹ️ Bạn đã gửi yêu cầu đồng bộ rồi. Vui lòng chờ Admin xử lý."

    username = (from_user.get("username") or "").strip()
    name = " ".join(filter(None, [from_user.get("first_name"), from_user.get("last_name")]))
    titles = linked_group_titles(db)
    titles.update({g["group_chat_id"]: g.get("title") or g["group_chat_id"] for g in get_config(db)})
    group_ids = [gid for gid in db.scalars(select(TelegramGroupMember.group_chat_id).where(
        TelegramGroupMember.telegram_user_id == user_id, TelegramGroupMember.is_member.is_(True)
    )) if gid in titles]
    groups = [titles[gid] for gid in group_ids]
    suggested, reason = suggest_customer(
        db, user_id=user_id, username=username, full_name=name, group_ids=group_ids
    )
    suggest_line = (
        f"\n💡 <b>Gợi ý:</b> {html.escape(suggested.name)} (ID <code>{suggested.id}</code>, {reason})"
        if suggested else ""
    )
    try:
        sent = connector.send_admin_message(
            "🔔 <b>YÊU CẦU ĐỒNG BỘ HỆ THỐNG</b>\n\n"
            f"• Chat ID: <code>{html.escape(user_id)}</code>\n"
            f"• Username: {html.escape('@' + username if username else 'Không có')}\n"
            f"• Tên hiển thị: {html.escape(name or '—')}\n"
            f"• Nhóm đã thấy: {html.escape(', '.join(groups) or 'Chưa ghi nhận')}\n"
            "• Ghi chú: Đồng bộ hệ thống"
            f"{suggest_line}",
            reply_markup=request_markup(user_id, suggested),
        )
    except Exception as exc:  # noqa: BLE001 - chuỗi lỗi có thể chứa token
        logger.warning("Không gửi được yêu cầu đồng bộ cho Admin: %s", type(exc).__name__)
        return False, "⚠️ Chưa gửi được cho Admin. Vui lòng thử lại sau."
    db.add(AuditLog(actor=f"tg:{user_id}", action=SYNC_ACTION, entity_type="telegram_user",
                    entity_id=user_id, detail={"username": username or None, "full_name": name,
                                              "admin_chat_id": connector.admin_chat_id,
                                              "message_id": sent.get("message_id")}))
    db.commit()
    # Đồng bộ xong ở chat riêng -> xoá ngay tin nhắc đang chờ của khách trong nhóm (chỉ tin của bot).
    try:
        delete_user_group_reminders(db, connector, user_id)
    except Exception as exc:  # noqa: BLE001 - xoá tin nhắc không được làm hỏng luồng đồng bộ
        logger.warning("Không xoá được tin nhắc sau khi đồng bộ: %s", type(exc).__name__)
    return True, "✅ <b>Đã gửi thông tin đồng bộ cho Admin.</b>"


# ---------------------------------------------------------------- nhắc trong nhóm / nhắn riêng

def _deep_link_markup(connector: TelegramBotConnector) -> Optional[dict[str, Any]]:
    try:
        bot_username = (connector.get_me().get("result") or {}).get("username")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Không lấy được username của bot: %s", type(exc).__name__)
        return None
    if not bot_username:
        return None
    return {"inline_keyboard": [[
        {"text": "👉 Bấm vào đây để đồng bộ riêng", "url": f"https://t.me/{bot_username}?start=sync"}
    ]]}


def _mark_reminded(db: Session, user_id: str, now: datetime) -> None:
    db.execute(sql_update(TelegramGroupMember).where(TelegramGroupMember.telegram_user_id == user_id)
               .values(last_reminded_at=now), execution_options={"synchronize_session": "fetch"})
    db.add(AuditLog(actor="system", action="TELEGRAM_SYNC_REMINDER", entity_type="telegram_user",
                    entity_id=user_id, created_at=now))


def _queue_reminder_deletion(
    db: Session, chat_id: str, message_id: Optional[int], user_id: Optional[str], delete_at: datetime
) -> None:
    """Ghi tin bot vừa gửi vào hàng đợi xoá bền vững (DB). Chỉ nhận message_id do chính bot gửi."""
    if message_id is None:
        return
    uid = str(user_id) if user_id else None
    existing = db.scalar(select(TelegramPendingDeletion).where(
        TelegramPendingDeletion.chat_id == str(chat_id),
        TelegramPendingDeletion.message_id == int(message_id),
    ))
    if existing is not None:
        existing.telegram_user_id = uid
        existing.delete_at = delete_at
        return
    db.add(TelegramPendingDeletion(
        chat_id=str(chat_id), message_id=int(message_id),
        telegram_user_id=uid, reason="sync_reminder", delete_at=delete_at,
    ))


def _clear_member_reminder(db: Session, chat_id: str, message_id: int) -> None:
    db.execute(sql_update(TelegramGroupMember).where(
        TelegramGroupMember.group_chat_id == str(chat_id),
        TelegramGroupMember.reminder_message_id == message_id,
    ).values(reminder_message_id=None), execution_options={"synchronize_session": "fetch"})


def _post_in_group(
    db: Session, connector: TelegramBotConnector, member: TelegramGroupMember, text: str, now: datetime
) -> None:
    sent = connector.send_message(
        member.group_chat_id, text, reply_markup=_deep_link_markup(connector), silent=True
    )
    _mark_reminded(db, member.telegram_user_id, now)
    message_id = sent.get("message_id")
    member.reminder_message_id = message_id
    # Hẹn xoá bền vững trong DB: job quét lại sẽ xoá kể cả khi tiến trình restart.
    _queue_reminder_deletion(db, member.group_chat_id, message_id, member.telegram_user_id,
                             now + AUTO_DELETE_AFTER)


def welcome_new_member(
    db: Session, update: dict[str, Any], connector: TelegramBotConnector, now: Optional[datetime] = None
) -> None:
    """Chào người vừa vào nhóm có bật tự động nhắc. Lỗi ở đây không được chặn bot."""
    event = update.get("chat_member") or {}
    old, new = event.get("old_chat_member") or {}, event.get("new_chat_member") or {}
    user = new.get("user") or {}
    group_id = str((event.get("chat") or {}).get("id"))
    joined = old.get("status") in ("left", "kicked") and new.get("status") in ("member", "restricted")
    if not joined or user.get("is_bot") or user.get("id") is None:
        return
    try:
        now = now or datetime.now(timezone.utc)
        if not any(g["group_chat_id"] == group_id and g.get("auto_remind") for g in get_config(db)):
            return
        if telegram_delivery_paused(db):
            return
        member = db.scalar(select(TelegramGroupMember).where(
            TelegramGroupMember.group_chat_id == group_id,
            TelegramGroupMember.telegram_user_id == str(user["id"]),
            TelegramGroupMember.is_member.is_(True),
        ))
        if member is None or _is_synced(member, *_synced_filter(db, connector)):
            return
        last = _last_reminded(db).get(member.telegram_user_id)
        if last and now - last < REMIND_COOLDOWN:  # webhook gửi lại hoặc ra/vào liên tục
            return
        _post_in_group(db, connector, member, (
            f"👋 Chào mừng {_mention(member)}!\n"
            "Hệ thống chưa ghi nhận Chat ID của bạn. Bấm nút bên dưới (hoặc nhắn riêng cho bot và gõ /myid), "
            "rồi chọn <b>Gửi cho Admin</b> để đồng bộ."
        ), now)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("Không gửi được tin chào thành viên mới: %s", type(exc).__name__)


def delete_due_reminders(db: Session, connector: TelegramBotConnector, now: datetime) -> int:
    """Xoá mọi tin nhắc trong nhóm đã tới hạn (delete_at <= now). Bền vững: đọc từ DB nên
    chạy đúng kể cả sau khi Railway restart. Chỉ xoá message_id của chính bot."""
    rows = list(db.scalars(select(TelegramPendingDeletion).where(
        TelegramPendingDeletion.delete_at <= now,
    )))
    for row in rows:
        connector.delete_message(row.chat_id, row.message_id)  # chỉ thử một lần; lỗi/thiếu quyền vẫn gỡ hàng đợi
        _clear_member_reminder(db, row.chat_id, row.message_id)
        db.delete(row)
    db.commit()
    return len(rows)


def delete_user_group_reminders(db: Session, connector: TelegramBotConnector, user_id: str) -> int:
    """Khách đồng bộ xong ở chat riêng -> xoá NGAY các tin nhắc đang chờ của chính họ trong nhóm.
    Chỉ đụng tin do bot gửi đã ghi trong hàng đợi, không bao giờ xoá tin của người dùng."""
    uid = str(user_id or "").strip()
    if not uid:
        return 0
    rows = list(db.scalars(select(TelegramPendingDeletion).where(
        TelegramPendingDeletion.telegram_user_id == uid,
    )))
    for row in rows:
        connector.delete_message(row.chat_id, row.message_id)
        _clear_member_reminder(db, row.chat_id, row.message_id)
        db.delete(row)
    db.commit()
    return len(rows)


# Giữ tên cũ cho tương thích: nay dựa trên hàng đợi xoá bền vững.
def delete_expired_reminders(db: Session, connector: TelegramBotConnector, now: datetime) -> int:
    return delete_due_reminders(db, connector, now)


def remind_next(
    db: Session, connector: TelegramBotConnector, *, now: Optional[datetime] = None, manual: bool = False
) -> str:
    """Nhắc đúng một người. manual=True bỏ qua khung giờ và giãn cách 15 phút, không bỏ qua cooldown 24h."""
    now = now or datetime.now(timezone.utc)
    group_ids = [g["group_chat_id"] for g in get_config(db) if g.get("auto_remind")]
    if not group_ids:
        return "Chưa có nhóm nào bật tự động nhắc."
    if telegram_delivery_paused(db):
        return "Đang tạm ngưng gửi tin nhắn Telegram."
    if not manual:
        if now.astimezone(VN_TZ).hour not in ACTIVE_HOURS:
            return "Ngoài khung giờ nhắc (08:00–21:00)."
        newest = db.scalar(select(func.max(TelegramGroupMember.last_reminded_at)))
        if newest is not None and newest.tzinfo is None:
            newest = newest.replace(tzinfo=timezone.utc)
        if newest is not None and now - newest < REMIND_INTERVAL:
            return "Chưa tới lượt nhắc tiếp theo."
    last = _last_reminded(db)
    member = next((
        m for m in unsynced_members(db, connector, group_ids)
        if m.telegram_user_id not in last or now - last[m.telegram_user_id] >= REMIND_COOLDOWN
    ), None)
    if member is None:
        return "Không còn ai cần nhắc lúc này."

    try:
        # Bot API chỉ cho nhắn riêng người đã từng /start bot; còn lại sẽ lỗi và chuyển sang nhắc trong nhóm.
        connector.send_message(member.telegram_user_id, (
            f"👋 Chào {html.escape(member.full_name or 'bạn')},\n"
            "Tài khoản Telegram của bạn chưa được gắn vào hệ thống.\n\n"
            f"• Chat ID: <code>{html.escape(member.telegram_user_id)}</code>\n\n"
            "Bấm nút bên dưới để gửi đồng bộ cho Admin:"
        ), reply_markup=SYNC_MARKUP)
        _mark_reminded(db, member.telegram_user_id, now)
        db.commit()
        return f"Đã nhắn riêng cho {html.escape(label(member))}."
    except TelegramDeliveryPaused:
        return "Đang tạm ngưng gửi tin nhắn Telegram."
    except Exception:  # noqa: BLE001
        pass

    try:
        _post_in_group(db, connector, member, (
            f"🔔 Chào {_mention(member)}, hệ thống chưa ghi nhận Chat ID của bạn.\n"
            "Bấm nút bên dưới (hoặc nhắn riêng cho bot và gõ /myid) để gửi đồng bộ cho Admin."
        ), now)
        db.commit()
        return f"Đã nhắc im lặng {html.escape(label(member))} trong nhóm."
    except Exception as exc:  # noqa: BLE001
        # Vẫn tính một lượt để một người gửi lỗi không chặn cả hàng đợi.
        _mark_reminded(db, member.telegram_user_id, now)
        db.commit()
        logger.warning("Không gửi được tin nhắc đồng bộ: %s", type(exc).__name__)
        return f"Không gửi được cho {html.escape(label(member))}; sẽ thử lại sau 24 giờ."


def run_sync_reminder(
    db: Session, *, connector: TelegramBotConnector, now: Optional[datetime] = None
) -> str:
    now = now or datetime.now(timezone.utc)
    delete_due_reminders(db, connector, now)
    return remind_next(db, connector, now=now)


def run_sync_reminder_job() -> None:
    from app.services.telegram_bot import get_configured_telegram_connector

    with SessionLocal() as db:
        connector = get_configured_telegram_connector(db)
        if connector.mode == "mock" and settings.app_env != "local":
            return
        now = datetime.now(timezone.utc)
        delete_expired_menus(db, connector, now)
        # Luôn quét xoá tin nhắc tới hạn, kể cả khi không còn nhóm nào bật nhắc (tránh tin mồ côi).
        delete_due_reminders(db, connector, now)
        if get_config(db):
            remind_next(db, connector, now=now)
