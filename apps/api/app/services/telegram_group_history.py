"""Passive group history and scoped read access; never calls Telegram or an LLM."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, or_, select, update as sql_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import resolve_staff_scope
from app.models.customer import Customer, get_customer_telegram_contacts
from app.models.staff import StaffMember, StaffUser
from app.models.team import Team
from app.models.telegram import TelegramBotConfig, TelegramGroup, TelegramMessage
from app.services.telegram_group_watch import get_config

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def history_groups(db: Session) -> dict[str, dict[str, Any]]:
    groups = {str(g["group_chat_id"]): {"title": g.get("title") or str(g["group_chat_id"]),
              "customer_ids": set(), "team_ids": set()} for g in get_config(db)
              if str(g["group_chat_id"]).startswith("-")}
    teams = db.scalars(select(Team).where(Team.is_active.is_(True))).all()
    customers = db.scalars(select(Customer).where(Customer.is_active.is_(True))).all()
    for obj in [*teams, *customers]:
        gid = (obj.group_chat_id or "").strip()
        if gid.startswith("-"):
            group = groups.setdefault(gid, {"title": obj.name, "customer_ids": set(), "team_ids": set()})
            group["team_ids" if isinstance(obj, Team) else "customer_ids"].add(obj.id)
    team_groups = {t.id: t.group_chat_id.strip() for t in teams if t.group_chat_id and t.group_chat_id.strip() in groups}
    for customer in customers:
        if customer.team_id in team_groups:
            groups[team_groups[customer.team_id]]["customer_ids"].add(customer.id)
        for contact in get_customer_telegram_contacts(customer):
            gid = contact["chat_id"]
            if gid.startswith("-"):
                group = groups.setdefault(gid, {"title": customer.name, "customer_ids": set(), "team_ids": set()})
                group["customer_ids"].add(customer.id)
    # D-099: mọi nhóm bot đã thấy đều có lịch sử (kể cả chưa gắn Customer/Team); chỉ Admin đọc nhóm chưa gắn.
    for row in db.scalars(select(TelegramGroup)):
        gid = (row.group_chat_id or "").strip()
        if not gid.startswith("-"):
            continue
        group = groups.setdefault(gid, {"title": row.title or gid, "customer_ids": set(), "team_ids": set()})
        if row.is_active and row.title:
            group["title"] = row.title
    return groups


_MEDIA_KINDS = (("photo", "Ảnh"), ("video", "Video"), ("voice", "Tin nhắn thoại"),
                ("document", "Tệp"), ("sticker", "Sticker"), ("audio", "Âm thanh"))


def _media_info(message: dict[str, Any]) -> dict[str, Any]:
    """media_type / telegram_file_id / mime của tin; is_image=True khi có thể đưa cho AI Vision."""
    photo = message.get("photo")
    if isinstance(photo, list) and photo and isinstance(photo[-1], dict):
        return {"media_type": "photo", "file_id": photo[-1].get("file_id"), "mime": "image/jpeg", "is_image": True}
    for kind, _label in _MEDIA_KINDS[1:]:
        item = message.get(kind)
        if isinstance(item, dict):
            mime = str(item.get("mime_type") or "")[:64] or None
            return {"media_type": kind, "file_id": item.get("file_id"), "mime": mime,
                    "is_image": kind == "document" and bool(mime and mime.startswith("image/"))}
    return {"media_type": None, "file_id": None, "mime": None, "is_image": False}


def _reply_info(message: dict[str, Any]) -> dict[str, Any]:
    """Tin được reply (D-101). Thiếu/không hợp lệ thì toàn None; văn bản bị cắt để giới hạn kích thước."""
    reply = message.get("reply_to_message")
    if not isinstance(reply, dict):
        return {"id": None, "text": None, "name": None, "sender_id": None}
    rid = reply.get("message_id")
    text = (reply.get("text") or reply.get("caption") or "").strip()
    if not text:
        text = next((f"[{label}]" for kind, label in _MEDIA_KINDS if reply.get(kind)), "")
    sender = reply.get("from") or {}
    chat = reply.get("sender_chat") or {}
    name = (chat.get("title") or " ".join(filter(None, [sender.get("first_name"), sender.get("last_name")]))
            or ("@" + sender["username"] if sender.get("username") else ""))
    return {"id": rid if isinstance(rid, int) and not isinstance(rid, bool) and rid > 0 else None,
            "text": text[:1000] or None, "name": name[:255] or None,
            "sender_id": (str(sender["id"])[:32] if sender.get("id") is not None and not chat else None)}


def _ensure_group_row(db: Session, gid: str, title: str) -> None:
    row = db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == gid))
    if row is None:
        try:
            with db.begin_nested():
                db.add(TelegramGroup(group_chat_id=gid, title=title[:255], is_active=True))
                db.flush()
        except IntegrityError:
            pass  # webhook song song đã tạo
    elif not row.title and title:
        row.title = title[:255]


def _timestamp(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), timezone.utc) if value is not None else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def record_group_message(db: Session, update: dict[str, Any], connector: Any) -> None:
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    if chat.get("type") not in ("group", "supergroup"):
        return
    gid = str(chat.get("id") or "")
    if not gid:
        return
    group = history_groups(db).get(gid)
    if group is None:  # D-099: nhóm lạ vẫn được ghi (chưa gắn Customer/Team, chỉ Admin đọc)
        _ensure_group_row(db, gid, (chat.get("title") or "").strip() or gid)
        group = history_groups(db).get(gid)
    if group is None:
        return
    media = _media_info(message)
    text = (message.get("text") or message.get("caption") or "").strip()
    caption_text = text
    if not text:
        for kind, label in _MEDIA_KINDS:
            if message.get(kind):
                text = f"[{label}]"
                break
    if not text:
        return
    sender = message.get("from") or {}
    anonymous = message.get("sender_chat") or {}
    sender_id = str(sender.get("id") or "") if not anonymous else ""
    role = "UNKNOWN"
    member = db.scalar(select(StaffMember).where(StaffMember.telegram_chat_id == sender_id,
                                                StaffMember.status == "ACTIVE")) if sender_id else None
    linked_user = db.get(StaffUser, member.user_id) if member and member.user_id else None
    if sender_id and sender_id == str(connector.admin_chat_id or "").strip():
        role = "ADMIN"
    elif member:
        role = "ADMIN" if linked_user and linked_user.is_active and linked_user.role in ("OWNER", "ADMIN") else "STAFF"
    customers = db.scalars(select(Customer).where(Customer.id.in_(group["customer_ids"]))).all() if group["customer_ids"] else []
    known_customers = [c for c in db.scalars(select(Customer).where(Customer.is_active.is_(True))) if sender_id and any(
        contact["chat_id"] == sender_id for contact in get_customer_telegram_contacts(c))]
    sender_customers = [c for c in known_customers if c.id in group["customer_ids"]]
    if role == "UNKNOWN" and known_customers:
        role = "CUSTOMER"
    elif role == "UNKNOWN" and sender_id:
        from app.services.telegram_groups import is_admin_or_staff

        if is_admin_or_staff(db, connector, sender_id):
            role = "STAFF"
    # A Team-wide message has no single owner; never guess one from a sender's display name.
    customer_id = customers[0].id if len(customers) == 1 and not group["team_ids"] else None
    if customers:
        from app.services.telegram_bot import TelegramBotAgent

        caption_customer = TelegramBotAgent._match_customer_in_caption(customers, text)
        if caption_customer:
            customer_id = caption_customer.id
    if len(sender_customers) == 1 and role == "CUSTOMER":
        customer_id = sender_customers[0].id
    display = (anonymous.get("title") or " ".join(filter(None, [sender.get("first_name"), sender.get("last_name")]))
               or ("@" + sender["username"] if sender.get("username") else sender_id) or "Không xác định")
    mid = message.get("message_id")
    mid = mid if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0 else None
    row = db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == gid,
                                                TelegramMessage.telegram_message_id == mid)) if mid is not None else None
    edited = _timestamp(message.get("edit_date"))
    if row:
        if edited:
            db.execute(sql_update(TelegramMessage).where(
                TelegramMessage.id == row.id,
                or_(TelegramMessage.edited_at.is_(None), TelegramMessage.edited_at < edited),
            ).values(text=f"[Group {group['title']}] {text}", edited_at=edited))
            db.commit()
        return
    from app.services.telegram_bill_ai import looks_like_transfer_text

    reply = _reply_info(message)
    scan = (media["is_image"] and media["file_id"]) or (not media["media_type"] and looks_like_transfer_text(caption_text))
    row = TelegramMessage(chat_id=gid, customer_id=customer_id, direction="INBOUND", is_read=False,
                          text=f"[Group {group['title']}] {text}", username=(sender.get("username") or display)[:64],
                          sender_telegram_id=sender_id[:32] or None, sender_display_name=display[:255], sender_role=role,
                          telegram_message_id=mid, sent_at=_timestamp(message.get("date")), edited_at=edited,
                          group_title=group["title"][:255], sender_username=(sender.get("username") or None),
                          media_type=media["media_type"], telegram_file_id=media["file_id"], media_mime=media["mime"],
                          bill_scan_status="QUEUED" if scan and mid is not None else None,
                          reply_to_message_id=reply["id"], reply_to_text=reply["text"],
                          reply_to_sender_name=reply["name"], reply_to_sender_telegram_id=reply["sender_id"])
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        if mid is None or db.scalar(select(TelegramMessage.id).where(
                TelegramMessage.chat_id == gid, TelegramMessage.telegram_message_id == mid)) is None:
            raise
        if edited:
            db.execute(sql_update(TelegramMessage).where(
                TelegramMessage.chat_id == gid, TelegramMessage.telegram_message_id == mid,
                or_(TelegramMessage.edited_at.is_(None), TelegramMessage.edited_at < edited),
            ).values(text=f"[Group {group['title']}] {text}", edited_at=edited))
    db.commit()


def queued_bill_scan_ids(db: Session, update: dict[str, Any]) -> list[int]:
    """ID dòng lịch sử vừa ghi từ update này và đang chờ AI bóc bill (rỗng nếu không có)."""
    message = update.get("message") or {}
    mid = message.get("message_id")
    chat = message.get("chat") or {}
    if chat.get("type") not in ("group", "supergroup") or not isinstance(mid, int) or isinstance(mid, bool):
        return []
    db.rollback()
    return list(db.scalars(select(TelegramMessage.id).where(
        TelegramMessage.chat_id == str(chat.get("id")), TelegramMessage.telegram_message_id == mid,
        TelegramMessage.bill_scan_status == "QUEUED")))


def _reader_scope(db: Session, context: Any) -> dict[str, Any] | None:
    if context.role != "staff" or str(context.telegram_chat_id or "").startswith("-"):
        return None
    if context.staff_user_id is not None:
        user = db.get(StaffUser, context.staff_user_id, populate_existing=True)
        return resolve_staff_scope(db, user) if user and user.is_active else None
    cid = str(context.telegram_chat_id or "").strip()
    if not cid:
        return None
    cfg = db.scalar(select(TelegramBotConfig).where(TelegramBotConfig.is_active.is_(True)).order_by(desc(TelegramBotConfig.id)).limit(1))
    admin_id = (cfg.admin_chat_id if cfg else settings.telegram_admin_chat_id) or ""
    if cid == admin_id.strip() and not cid.startswith("-"):
        return {"is_admin": True, "customer_ids": None, "team_ids": None}
    member = db.scalar(select(StaffMember).where(StaffMember.telegram_chat_id == cid, StaffMember.status == "ACTIVE"))
    user = db.get(StaffUser, member.user_id, populate_existing=True) if member and member.user_id else None
    return resolve_staff_scope(db, user) if user and user.is_active else None


def _date_bound(value: str | None, *, end: bool = False) -> datetime | None:
    if not value:
        return None
    if len(value) == 10:
        day = date.fromisoformat(value) + (timedelta(days=1) if end else timedelta())
        return datetime.combine(day, time.min, VN_TZ).astimezone(timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=VN_TZ)).astimezone(timezone.utc)


def read_group_history(db: Session, context: Any, group_chat_id: str | None = None, group_name: str | None = None,
                       customer_id: int | None = None, from_date: str | None = None, to_date: str | None = None,
                       keyword: str | None = None, limit: int = 50, offset: int = 0, **kwargs: Any) -> dict[str, Any]:
    denied = {"status": "forbidden", "http_status": 403, "message": "Bạn không có quyền đọc lịch sử nhóm/khách này."}
    scope = _reader_scope(db, context)
    if scope is None:
        return denied
    try:
        if any(value is not None and not isinstance(value, str)
               for value in (group_chat_id, group_name, from_date, to_date, keyword)):
            raise ValueError()
        limit, offset = max(1, min(int(limit), 200)), int(offset)
        customer_id = int(customer_id) if customer_id is not None else None
        start, end = _date_bound(from_date), _date_bound(to_date, end=True)
        if offset < 0 or offset > 10000 or (start and end and start >= end) or (keyword and len(keyword) > 200):
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        return {"status": "invalid_parameters", "message": "Bộ lọc ngày/phân trang không hợp lệ (ngày ISO, offset 0–10000)."}
    groups = history_groups(db)
    allowed_ids = set(scope["customer_ids"] or [])
    if customer_id is not None and not scope["is_admin"] and customer_id not in allowed_ids:
        return denied
    permitted = {}
    for gid, group in groups.items():
        complete_scope = (group["customer_ids"] and group["customer_ids"] <= allowed_ids)
        team_scope = group["team_ids"] and group["team_ids"] <= set(scope["team_ids"] or [])
        if scope["is_admin"] or (complete_scope or team_scope):
            # A Team assignment never grants a second unrelated customer sharing the same group.
            if scope["is_admin"] or not (group["customer_ids"] - allowed_ids):
                permitted[gid] = group
    if group_chat_id is not None:
        gid = str(group_chat_id).strip()
        if gid not in permitted:
            return denied if not scope["is_admin"] else {"status": "not_found", "message": "Nhóm không nằm trong danh sách theo dõi."}
        permitted = {gid: permitted[gid]}
    if group_name:
        permitted = {gid: g for gid, g in permitted.items() if group_name.casefold() in g["title"].casefold()}
        if not permitted and not scope["is_admin"]:
            return denied
    if customer_id is not None:
        permitted = {gid: g for gid, g in permitted.items() if customer_id in g["customer_ids"]}
    stmt = select(TelegramMessage).where(TelegramMessage.chat_id.in_(list(permitted)))
    if customer_id is not None:
        stmt = stmt.where(or_(TelegramMessage.customer_id.is_(None), TelegramMessage.customer_id == customer_id))
    if not scope["is_admin"]:
        stmt = stmt.where(or_(TelegramMessage.customer_id.is_(None), TelegramMessage.customer_id.in_(allowed_ids)))
    moment = func.coalesce(TelegramMessage.sent_at, TelegramMessage.created_at)
    if start:
        stmt = stmt.where(moment >= start.replace(tzinfo=None))
    if end:
        stmt = stmt.where(moment < end.replace(tzinfo=None))
    if keyword:
        stmt = stmt.where(TelegramMessage.text.icontains(keyword, autoescape=True))
    message_order = func.coalesce(TelegramMessage.telegram_message_id, TelegramMessage.id)
    rows = list(db.scalars(stmt.order_by(moment.desc(), message_order.desc(), TelegramMessage.id.desc()).offset(offset).limit(limit + 1)))
    has_more = len(rows) > limit
    items = []
    for msg in reversed(rows[:limit]):
        stamp = msg.sent_at or msg.created_at
        sender = msg.sender_display_name or msg.username or "Không xác định"
        items.append({"id": msg.id, "group_chat_id": msg.chat_id, "group_name": permitted[msg.chat_id]["title"],
                      "customer_id": msg.customer_id, "sender_telegram_id": msg.sender_telegram_id,
                      "sender_display_name": sender, "sender_role": msg.sender_role or "UNKNOWN",
                      "telegram_message_id": msg.telegram_message_id, "sent_at": msg.sent_at.isoformat() if msg.sent_at else None,
                      "recorded_at": msg.created_at.isoformat(), "time_source": "telegram" if msg.sent_at else "recorded",
                      "edited_at": msg.edited_at.isoformat() if msg.edited_at else None,
                      "sender_username": msg.sender_username, "media_type": msg.media_type,
                      "has_media": bool(msg.media_type), "reply_to_message_id": msg.reply_to_message_id,
                      "reply_to_text": msg.reply_to_text, "reply_to_sender_name": msg.reply_to_sender_name, "direction": msg.direction, "is_read": msg.is_read, "text": msg.text,
                      "line": f"[{stamp.astimezone(VN_TZ).isoformat()}] {sender}: {msg.text}"})
    return {"status": "success", "count": len(items), "messages": items, "timezone": "Asia/Ho_Chi_Minh",
            "has_more": has_more, "next_offset": offset + limit if has_more else None,
            "transcript": "\n".join(item["line"] for item in items)}
