"""Admin duyệt yêu cầu đồng bộ: gắn Telegram vào hồ sơ khách hàng hoặc bỏ qua.

Gắn Telegram vào khách là cấp quyền xem số dư/tài khoản của khách đó qua bot, nên:
chỉ gắn người đã tự bấm gửi yêu cầu, không ghi đè liên hệ đang có, không gắn một ID cho hai khách.
"""
from __future__ import annotations

import html
import logging
from typing import Any, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramAPIError, TelegramBotConnector
from app.models.customer import (
    Customer,
    get_customer_telegram_contacts,
    parse_extra_telegram_contacts,
    serialize_extra_telegram_contacts,
)
from app.models.finance import AuditLog
from app.models.staff import StaffMember
from app.models.telegram import TelegramGroupMember
from app.services.telegram_group_watch import _match_by_name

logger = logging.getLogger(__name__)
SYNC_ACTION = "TELEGRAM_SYNC_REQUEST"
BOUND_ACTION = "TELEGRAM_SYNC_BOUND"
IGNORED_ACTION = "TELEGRAM_SYNC_IGNORED"
ADMIN_CALLBACK_PREFIXES = ("adm_bind:", "adm_pick:", "adm_ignore:")
PAGE_SIZE = 5


def _active_customers(db: Session) -> list[Customer]:
    return list(db.scalars(select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.name)))


def _unlinked(customers: list[Customer]) -> list[Customer]:
    """Khách chưa có Chat ID nào."""
    return [c for c in customers if not any(x["chat_id"] for x in get_customer_telegram_contacts(c))]


def suggest_customer(
    db: Session, *, user_id: str, username: str, full_name: str, group_ids: list[str], include_linked: bool = False,
    customers: Optional[list[Customer]] = None,
) -> tuple[Optional[Customer], str]:
    """Chỉ gợi ý một khách khớp; Web có thể chọn khách đã gắn để thêm liên hệ phụ."""
    customers = _active_customers(db) if customers is None else customers
    if username:
        found = [c for c in customers if any(
            x["username"].lower() == username.lower() and (include_linked or x["chat_id"] in ("", user_id))
            for x in get_customer_telegram_contacts(c)
        )]
        if len(found) == 1:
            return found[0], "trùng username đã khai"
    unlinked = _unlinked(customers)
    in_group = [c for c in unlinked if (c.group_chat_id or "").strip() in group_ids]
    if len(in_group) == 1:
        return in_group[0], "khách duy nhất chưa gắn của nhóm này"
    named = _match_by_name(customers if include_linked else unlinked,
                           TelegramGroupMember(full_name=full_name, username=username or None))
    return (named, "trùng tên") if named else (None, "")


def request_markup(user_id: str, suggested: Optional[Customer]) -> dict[str, Any]:
    rows = []
    if suggested is not None:
        rows.append([{"text": f"✅ Gắn vào: {suggested.name}"[:60], "callback_data": f"adm_bind:{user_id}:{suggested.id}"}])
    rows.append([{"text": "🔍 Chọn khách hàng khác...", "callback_data": f"adm_pick:{user_id}:0"}])
    rows.append([{"text": "🗑 Bỏ qua (Không gắn)", "callback_data": f"adm_ignore:{user_id}"}])
    return {"inline_keyboard": rows}


def _picker_markup(db: Session, user_id: str, page: int) -> Optional[dict[str, Any]]:
    customers = _unlinked(_active_customers(db))
    if not customers:
        return None
    page = max(0, min(page, (len(customers) - 1) // PAGE_SIZE))
    rows = [
        [{"text": f"👤 {c.name}"[:60], "callback_data": f"adm_bind:{user_id}:{c.id}"}]
        for c in customers[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    ]
    nav = []
    if page > 0:
        nav.append({"text": "⬅️ Trang trước", "callback_data": f"adm_pick:{user_id}:{page - 1}"})
    if (page + 1) * PAGE_SIZE < len(customers):
        nav.append({"text": "Trang sau ➡️", "callback_data": f"adm_pick:{user_id}:{page + 1}"})
    if nav:
        rows.append(nav)
    rows.append([{"text": "🗑 Bỏ qua", "callback_data": f"adm_ignore:{user_id}"}])
    return {"inline_keyboard": rows}


def _latest_request(db: Session, user_id: str) -> Optional[AuditLog]:
    return db.scalar(select(AuditLog).where(AuditLog.action == SYNC_ACTION, AuditLog.entity_id == user_id)
                     .order_by(desc(AuditLog.id)).limit(1))


def _current_username(db: Session, request: AuditLog) -> str:
    """Username mới nhất: ưu tiên lần thấy gần nhất trong nhóm, nếu không thì lúc gửi yêu cầu."""
    member = db.scalar(select(TelegramGroupMember).where(
        TelegramGroupMember.telegram_user_id == request.entity_id
    ).order_by(desc(TelegramGroupMember.last_seen_at)).limit(1))
    if member is not None and member.last_seen_at > request.created_at:
        return member.username or ""
    return (request.detail or {}).get("username") or ""


def bind_customer(
    db: Session, connector: TelegramBotConnector, *, user_id: str, customer_id: int, actor: str,
    slot: str = "auto", allow_observed: bool = False,
) -> tuple[bool, str]:
    """(thành công, nội dung HTML cho Admin)."""
    request = _latest_request(db, user_id)
    member = db.scalar(select(TelegramGroupMember).where(
        TelegramGroupMember.telegram_user_id == user_id, TelegramGroupMember.is_member.is_(True)
    ).order_by(desc(TelegramGroupMember.last_seen_at)).limit(1))
    if request is None and not (allow_observed and member is not None):
        return False, "❌ Người này chưa gửi yêu cầu đồng bộ."
    customer = db.get(Customer, customer_id)
    if customer is None or not customer.is_active:
        return False, "❌ Không tìm thấy khách hàng đang hoạt động."
    internal = {str(connector.admin_chat_id or ""), *map(str, connector.allowed_chat_ids or [])}
    internal |= {(m.telegram_chat_id or "").strip() for m in db.scalars(select(StaffMember))}
    if user_id in internal:
        return False, "❌ ID này thuộc Admin/nhân viên; gắn vào khách sẽ làm mất quyền nội bộ."
    for other in _active_customers(db):
        if other.id != customer.id and any(x["chat_id"] == user_id for x in get_customer_telegram_contacts(other)):
            return False, f"❌ Chat ID này đã gắn cho khách <b>{html.escape(other.name)}</b>."
    if request is not None and request_resolved(db, request):
        return False, "❌ Yêu cầu này đã được xử lý; hãy tải lại danh sách."

    username = _current_username(db, request) if request else (member.username or "")
    primary_id = (customer.telegram_chat_id or "").strip()
    if slot == "primary" and primary_id and primary_id != user_id:
        return False, "❌ Khách đã có ID chính; hãy chọn gắn liên hệ phụ."
    primary_name = (customer.telegram_username or "").strip().lstrip("@")
    before = get_customer_telegram_contacts(customer)
    extras = parse_extra_telegram_contacts(customer.extra_telegram_contacts_json)
    extra = next((x for x in extras if x["chat_id"] == user_id or (
        not x["chat_id"] and username and x["username"].lower() == username.lower())), None)
    if primary_id == user_id or slot == "primary" or (
        slot == "auto" and extra is None and not primary_id and (not primary_name or primary_name.lower() == username.lower())
    ):
        customer.telegram_chat_id, customer.telegram_username = user_id, username or primary_name or None
        customer.extra_telegram_contacts_json = serialize_extra_telegram_contacts(
            [x for x in extras if x is not extra])
        slot = "liên hệ chính"
    else:
        if extra is None:
            extras.append({"chat_id": user_id, "username": username})
        else:
            extra["chat_id"], extra["username"] = user_id, username or extra["username"]
        customer.extra_telegram_contacts_json = serialize_extra_telegram_contacts(extras)
        slot = "liên hệ phụ"
    after = get_customer_telegram_contacts(customer)
    if before != after:
        db.add(AuditLog(actor=actor, action=BOUND_ACTION, entity_type="customer", entity_id=str(customer.id),
                        detail={"telegram_user_id": user_id, "before": before, "after": after}))
    db.commit()
    lines = [
        "✅ <b>ĐÃ GẮN KHÁCH HÀNG</b>",
        "",
        f"• Chat ID: <code>{html.escape(user_id)}</code>",
        f"• Khách hàng: {html.escape(customer.name)} ({slot})",
        f"• Username lưu: {html.escape('@' + username if username else 'Không có')}",
        f"• Người duyệt: {html.escape(actor)}",
    ]
    if not username:
        lines.append("⚠️ Bot chỉ xác thực khách khi khớp cả Chat ID và username: khách cần đặt username rồi gửi lại.")
    return True, "\n".join(lines)


def ignore_user(db: Session, user_id: str, actor: str) -> tuple[bool, str]:
    request = _latest_request(db, user_id)
    if request is not None and request_resolved(db, request):
        return False, "❌ Yêu cầu này đã được xử lý; hãy tải lại danh sách."
    # Dấu yêu cầu giữ người bị bỏ qua ngoài hàng đợi nhắc như trên Bot.
    if request is None:
        db.add(AuditLog(actor=actor, action=SYNC_ACTION, entity_type="telegram_user", entity_id=user_id,
                        detail={"ignored": True}))
    db.add(AuditLog(actor=actor, action=IGNORED_ACTION, entity_type="telegram_user", entity_id=user_id))
    db.commit()
    return True, (
        "🗑 <b>ĐÃ BỎ QUA YÊU CẦU ĐỒNG BỘ</b>\n"
        f"• Chat ID: <code>{user_id}</code>\n"
        "• <i>Người này không còn trong hàng đợi nhắc.</i>"
    )


def request_resolved(db: Session, request: AuditLog) -> bool:
    for event in db.scalars(select(AuditLog).where(
        AuditLog.id > request.id, AuditLog.action.in_([BOUND_ACTION, IGNORED_ACTION])
    )):
        uid = (event.detail or {}).get("telegram_user_id") if event.action == BOUND_ACTION else event.entity_id
        if uid == request.entity_id:
            return True
    return bool((request.detail or {}).get("ignored"))


def sync_approval_cards(
    db: Session, connector: TelegramBotConnector, user_id: str, text: str,
    *, exclude: tuple[Any, Any] = (None, None),
) -> Optional[bool]:
    """Khoá cả các thẻ cũ còn nút; lỗi Telegram không hoàn tác liên kết CRM đã lưu."""
    cards = set()
    missing_card = False
    for request in db.scalars(select(AuditLog).where(AuditLog.action == SYNC_ACTION, AuditLog.entity_id == user_id)):
        detail = request.detail or {}
        chat, message = detail.get("admin_chat_id"), detail.get("message_id")
        if "username" in detail and not (chat and message):
            missing_card = True  # Yêu cầu cũ chưa lưu vị trí thẻ; không thể tìm lại qua Bot API.
        if chat and message and (str(chat), str(message)) != tuple(map(str, exclude)):
            cards.add((str(chat), str(message)))
    if not cards:
        return False if missing_card else None
    synced = not missing_card
    for chat, message in cards:
        try:
            connector.edit_message_text(chat, message, text, {"inline_keyboard": []})
        except Exception as exc:  # noqa: BLE001 - không log lỗi có thể chứa token
            logger.warning("Không sửa được thẻ duyệt đồng bộ: %s", type(exc).__name__)
            synced = False
    return synced


def handle_admin_callback(
    db: Session, connector: TelegramBotConnector, data: str, chat_id: Any, message_id: Any, actor: str
) -> tuple[bool, str]:
    """Xử lý nút adm_*. Người gọi phải kiểm tra quyền Admin trước."""
    action, _, rest = data.partition(":")
    user_id, _, argument = rest.partition(":")
    if not user_id.isdigit() or (action != "adm_ignore" and not argument.isdigit()):
        return _reply(connector, chat_id, None, False, "❌ Dữ liệu nút không hợp lệ.")

    if action == "adm_pick":
        markup = _picker_markup(db, user_id, int(argument))
        if markup is None:
            return _reply(connector, chat_id, None, False, "Không còn khách hàng nào chưa gắn Telegram.")
        try:
            connector.edit_message_reply_markup(chat_id, message_id, markup)
        except TelegramAPIError:
            connector.send_message(chat_id, "Chọn khách hàng để gắn:", reply_markup=markup)
        return True, "Mở danh sách khách hàng"

    if action == "adm_ignore":
        ok, text = ignore_user(db, user_id, actor)
    else:
        ok, text = bind_customer(db, connector, user_id=user_id, customer_id=int(argument), actor=actor)
    if ok:
        sync_approval_cards(db, connector, user_id, text, exclude=(chat_id, message_id))
    # Gắn lỗi thì giữ nguyên thẻ để Admin chọn khách khác.
    return _reply(connector, chat_id, message_id if ok else None, ok, text)


def _reply(
    connector: TelegramBotConnector, chat_id: Any, message_id: Any, ok: bool, text: str,
    reply_markup: Optional[dict[str, Any]] = None,
) -> tuple[bool, str]:
    if message_id is not None:
        try:
            connector.edit_message_text(chat_id, message_id, text,
                                        reply_markup if reply_markup is not None else {"inline_keyboard": []})
            return ok, text
        except TelegramAPIError as exc:
            logger.warning("Không sửa được thẻ duyệt đồng bộ: %s", type(exc).__name__)
    connector.send_message(chat_id, text, reply_markup=reply_markup)
    return ok, text
