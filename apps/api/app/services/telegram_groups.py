"""Đồng bộ nhóm Telegram: ghi tên/trạng thái, báo Admin, gắn nhóm vào khách hàng.

Nhóm gắn vào khách sẽ nhận thông báo tài khoản của khách đó. Tên nhóm do người tạo nhóm tự đặt,
nên gợi ý một chạm chỉ hiện khi người thêm bot là Admin/nhân viên, và không ghi đè liên kết đang có.
"""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramBotConnector
from app.models.customer import Customer, get_customer_telegram_contacts
from app.models.finance import AuditLog, TelegramOutbox
from app.models.staff import StaffMember
from app.models.team import Team
from app.models.telegram import TelegramGroup
from app.services.telegram_binding import PAGE_SIZE, _active_customers, _reply
from app.services.telegram_group_watch import _normalize, get_config, refresh_webhook, save_config

logger = logging.getLogger(__name__)
GROUP_CALLBACK_PREFIXES = ("grp_bind:", "grp_pick:", "grp_ignore:", "grp_reset:", "grp_shared:")
_IN_CHAT = ("member", "administrator", "restricted")
MENU_CARD_TTL = timedelta(minutes=2)
MAX_WATCHED_GROUPS = 50  # cùng giới hạn với API cấu hình trên web


# ---------------------------------------------------------------- sự kiện nhóm

def _present(chat_member: dict[str, Any]) -> bool:
    return chat_member.get("status") in _IN_CHAT and chat_member.get("is_member", True)


def _upsert(db: Session, group_id: str, title: str, is_active: bool) -> tuple[TelegramGroup, bool, Optional[str]]:
    """(bản ghi, trạng thái hoạt động có đổi, tên cũ nếu đổi tên)."""
    row = db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == group_id))
    if row is None:
        row = TelegramGroup(group_chat_id=group_id, title=title, is_active=is_active)
        db.add(row)
        db.flush()
        return row, True, None
    changed, old_title = row.is_active != is_active, row.title if row.title != title else None
    row.title, row.is_active = title, is_active
    db.flush()
    return row, changed, old_title


def _linked_customer(db: Session, group_id: str) -> Optional[Customer]:
    return next((c for c in _active_customers(db) if (c.group_chat_id or "").strip() == group_id
                 or any(x["chat_id"] == group_id for x in get_customer_telegram_contacts(c))), None)


def _team(db: Session, group_id: str) -> Optional[Team]:
    return db.scalar(select(Team).where(Team.group_chat_id == group_id, Team.is_active.is_(True)).limit(1))


def _is_company_group(db: Session, group_id: str) -> bool:
    return any(g["group_chat_id"] == group_id for g in get_config(db))


def is_admin_or_staff(db: Session, connector: TelegramBotConnector, user_id: str) -> bool:
    """Admin, nhân viên CRM đang ACTIVE, hoặc ID trong whitelist mà không phải khách hàng."""
    if not user_id:
        return False
    if user_id == str(connector.admin_chat_id or "").strip():
        return True
    staff = db.scalars(select(StaffMember).where(StaffMember.status == "ACTIVE"))
    if any((m.telegram_chat_id or "").strip() == user_id for m in staff):
        return True
    return user_id in {str(c) for c in connector.allowed_chat_ids or []} and not any(
        x["chat_id"] == user_id for c in _active_customers(db) for x in get_customer_telegram_contacts(c)
    )


def _notify(
    db: Session, connector: TelegramBotConnector, text: str, markup: Optional[dict[str, Any]] = None
) -> Optional[dict[str, Any]]:
    """Kết quả gửi; None nếu không gửi được (đã xếp vào hàng đợi)."""
    try:
        return connector.send_admin_message(text, reply_markup=markup) or {}
    except Exception as exc:  # noqa: BLE001 - chuỗi lỗi có thể chứa token
        # Hàng đợi chỉ giữ được chữ: muốn có lại nút thì xóa bot khỏi nhóm rồi thêm lại.
        db.add(TelegramOutbox(message=text, last_error=type(exc).__name__))
        return None


def handle_group_event(db: Session, update: dict[str, Any], connector: TelegramBotConnector) -> bool:
    """my_chat_member hoặc tin đổi tên nhóm. True nếu update thuộc luồng này. Lỗi không được chặn bot."""
    member_event = update.get("my_chat_member")
    message = update.get("message") or {}
    event = member_event or (message if message.get("new_chat_title") else None)
    if not event:
        return False
    chat = event.get("chat") or {}
    if chat.get("type") not in ("group", "supergroup"):
        return False
    group_id = str(chat.get("id"))
    title = (message.get("new_chat_title") or chat.get("title") or "Nhóm không tên").strip()[:255]
    try:
        if member_event:
            was = _present(member_event.get("old_chat_member") or {})
            now_in = _present(member_event.get("new_chat_member") or {})
            if was == now_in:  # vd. được nâng quyền quản trị
                return True
        else:
            now_in = True
        row, changed, old_title = _upsert(db, group_id, title, now_in)
        if member_event and now_in:
            adder = member_event.get("from") or {}
            row.added_by_user_id = str(adder.get("id") or "") or None
            row.added_by_name = _display_name(adder)[:255]
        if member_event and changed and not now_in:
            _notify(db, connector, (
                "⚠️ <b>BOT ĐÃ RỜI / BỊ XÓA KHỎI NHÓM</b>\n\n"
                f"• Tên nhóm: {html.escape(title)}\n• Group ID: <code>{group_id}</code>"
            ))
        elif old_title:
            customer = _linked_customer(db, group_id)
            note = f"Khách: <b>{html.escape(customer.name)}</b>" if customer else "Chưa gắn khách"
            _notify(db, connector, (
                f"✏️ <b>NHÓM ĐỔI TÊN</b> ({note})\n\n• Group ID: <code>{group_id}</code>\n"
                f"• Tên cũ: {html.escape(old_title)}\n• Tên mới: {html.escape(title)}"
            ))
        if member_event and changed and now_in and not row.is_ignored and not (
            _linked_customer(db, group_id) or _team(db, group_id) or _is_company_group(db, group_id)
        ):
            _send_new_group_card(db, connector, row, member_event.get("from") or {})
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("Không đồng bộ được thông tin nhóm: %s", type(exc).__name__)
    return True


# ---------------------------------------------------------------- thẻ cho Admin

def suggest_customer_for_title(db: Session, title: str) -> Optional[Customer]:
    """Đúng một khách chưa có nhóm, tên (≥3 ký tự) nằm trọn từ trong tên nhóm."""
    haystack = f" {_normalize(title)} "
    found = [c for c in _active_customers(db) if not (c.group_chat_id or "").strip()
             and len(_normalize(c.name)) >= 3 and f" {_normalize(c.name)} " in haystack]
    return found[0] if len(found) == 1 else None


def _card_markup(group_id: str, suggested: Optional[Customer]) -> dict[str, Any]:
    rows = []
    if suggested is not None:
        rows.append([{"text": f"✅ Gắn nhóm vào: {suggested.name}"[:60],
                      "callback_data": f"grp_bind:{group_id}:{suggested.id}"}])
    rows.append([{"text": "🔍 Chọn khách hàng gắn nhóm...", "callback_data": f"grp_pick:{group_id}:0"}])
    rows.append([{"text": "👥 Nhóm chung (Chỉ quét & nhắc khách)", "callback_data": f"grp_shared:{group_id}"}])
    rows.append([{"text": "📌 Nhóm nội bộ / Bỏ qua", "callback_data": f"grp_ignore:{group_id}"}])
    return {"inline_keyboard": rows}


def _undo_markup(group_id: str) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": "↩️ Hoàn tác", "callback_data": f"grp_reset:{group_id}"}]]}


def _display_name(user: dict[str, Any]) -> str:
    name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")])) or "—"
    return f"{name} @{user['username']}" if user.get("username") else name


def _send_new_group_card(
    db: Session, connector: TelegramBotConnector, row: TelegramGroup, adder: dict[str, Any],
    *, heading: str = "ĐỒNG BỘ NHÓM TELEGRAM MỚI", who: str = "Người thêm bot",
) -> bool:
    adder_id = str(adder.get("id") or "")
    internal = is_admin_or_staff(db, connector, adder_id)
    suggested = suggest_customer_for_title(db, row.title) if internal else None
    text = (
        f"🆕 <b>{heading}</b>\n\n"
        f"• Tên nhóm: {html.escape(row.title)}\n"
        f"• Group ID: <code>{row.group_chat_id}</code>\n"
        f"• {who}: {html.escape(_display_name(adder))} (<code>{html.escape(adder_id or '?')}</code>)"
    )
    if not internal:
        text += "\n⚠️ <b>Người thêm bot không phải Admin/nhân viên.</b> Xác minh nhóm trước khi gắn."
    if suggested:
        text += f"\n💡 Gợi ý khớp tên nhóm: {html.escape(suggested.name)} (ID <code>{suggested.id}</code>)"
    sent = _notify(db, connector, text, _card_markup(row.group_chat_id, suggested))
    if sent is None:
        return False
    row.card_message_id = sent.get("message_id")
    return True


def edit_admin_card(
    connector: TelegramBotConnector, row: Optional[TelegramGroup], text: str, markup: Optional[dict[str, Any]]
) -> Optional[bool]:
    """Sửa thẻ duyệt đang lưu. None: không có thẻ; False: Telegram không cho sửa."""
    if row is None or row.card_message_id is None or not connector.admin_chat_id:
        return None
    try:
        connector.edit_message_text(connector.admin_chat_id, row.card_message_id, text, markup)
        return True
    except Exception as exc:  # noqa: BLE001 - chuỗi lỗi có thể chứa token
        logger.warning("Không sửa được thẻ duyệt nhóm: %s", type(exc).__name__)
        return False


# ---------------------------------------------------------------- thẻ menu trong nhóm
# Chỉ xoá message_id mà chính bot nhận về khi gửi; không bao giờ xoá tin của người dùng.

def send_group_menu(
    db: Session, connector: TelegramBotConnector, chat: dict[str, Any], text: str, markup: dict[str, Any]
) -> None:
    group_id = str(chat.get("id"))
    row, _changed, _old = _upsert(db, group_id, (chat.get("title") or "Nhóm không tên").strip()[:255], True)
    if row.menu_message_id is not None:  # mỗi nhóm chỉ giữ một thẻ
        connector.delete_message(group_id, row.menu_message_id)
    row.menu_message_id = connector.send_message(group_id, text, reply_markup=markup).get("message_id")
    row.menu_sent_at = datetime.now(timezone.utc)
    db.commit()


def delete_menu_card(db: Session, connector: TelegramBotConnector, group_id: str, message_id: Any) -> None:
    """Thẻ vừa được bấm: xoá ngay (message_id lấy từ callback của chính tin bot gửi)."""
    if message_id is None:
        return
    connector.delete_message(group_id, message_id)
    row = db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == group_id))
    if row is not None and row.menu_message_id == message_id:
        row.menu_message_id = None
        db.commit()


def delete_expired_menus(db: Session, connector: TelegramBotConnector, now: datetime) -> int:
    rows = list(db.scalars(select(TelegramGroup).where(
        TelegramGroup.menu_message_id.isnot(None), TelegramGroup.menu_sent_at <= now - MENU_CARD_TTL)))
    for row in rows:
        connector.delete_message(row.group_chat_id, row.menu_message_id)
        row.menu_message_id = None
    db.commit()
    return len(rows)


# ---------------------------------------------------------------- lệnh /sync_group

def _send_private(connector: TelegramBotConnector, user_id: str, text: str) -> None:
    try:
        connector.send_message(user_id, text)
    except Exception as exc:  # noqa: BLE001 - nhân viên chưa /start bot thì không nhắn riêng được
        logger.warning("Không nhắn riêng được kết quả /sync_group: %s", type(exc).__name__)


def sync_group_command(
    db: Session, connector: TelegramBotConnector, message: dict[str, Any]
) -> str:
    """Admin/nhân viên gõ trong nhóm để đẩy thẻ đồng bộ. Mọi phản hồi đi vào chat riêng. Trả về mã kết quả."""
    chat, actor = message.get("chat") or {}, message.get("from") or {}
    user_id = str(actor.get("id") or "")
    if not is_admin_or_staff(db, connector, user_id):
        return "ignored"  # im lặng: không để lộ lệnh nội bộ cho khách
    group_id = str(chat.get("id"))
    title = (chat.get("title") or "Nhóm không tên").strip()[:255]
    row, _changed, _old_title = _upsert(db, group_id, title, True)
    heading = f"• Tên nhóm: {html.escape(title)}\n• Group ID: <code>{group_id}</code>"

    team = _team(db, group_id)
    customer = _linked_customer(db, group_id)
    if team is not None or (customer is None and _is_company_group(db, group_id)):
        kind = f"Team {html.escape(team.name)}" if team else "nhóm công ty đang theo dõi"
        db.commit()
        _send_private(connector, user_id, f"ℹ️ <b>Nhóm này thuộc {kind}</b>\n\n{heading}\n• Không gắn vào khách hàng.")
        return "system_group"
    if customer is not None:
        db.commit()
        _send_private(connector, user_id, (
            f"✅ <b>Nhóm này đã được gắn sẵn</b>\n\n{heading}\n"
            f"• Khách hàng: {html.escape(customer.name)} (ID <code>{customer.id}</code>)\n• Đã đồng bộ tên nhóm."
        ))
        return "already_linked"

    row.is_ignored = False
    delivered = _send_new_group_card(
        db, connector, row, actor, heading="YÊU CẦU ĐỒNG BỘ NHÓM (/sync_group)", who="Người gõ lệnh"
    )
    db.commit()
    if user_id != str(connector.admin_chat_id or "").strip():
        _send_private(connector, user_id, (
            f"📤 Đã gửi yêu cầu đồng bộ nhóm <b>{html.escape(title)}</b> (<code>{group_id}</code>) cho Admin duyệt."
            if delivered else "⚠️ Chưa gửi được thẻ cho Admin. Vui lòng thử lại sau."
        ))
    elif not delivered:
        _send_private(connector, user_id, "⚠️ Chưa gửi được thẻ duyệt. Vui lòng thử lại sau.")
    return "card_sent" if delivered else "card_failed"


# ---------------------------------------------------------------- Admin bấm nút

def bind_group(db: Session, group_id: str, customer_id: int, actor: str) -> tuple[bool, str]:
    row = db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == group_id))
    customer = db.get(Customer, customer_id)
    if row is None or not row.is_active:
        return False, "❌ Bot không còn trong nhóm này."
    if customer is None or not customer.is_active:
        return False, "❌ Không tìm thấy khách hàng đang hoạt động."
    team = _team(db, group_id)
    if team is not None:
        return False, f"❌ Đây là nhóm của Team <b>{html.escape(team.name)}</b>."
    other = _linked_customer(db, group_id)
    if other is None and _is_company_group(db, group_id):
        return False, "❌ Đây là nhóm công ty đang theo dõi thành viên. Hãy hoàn tác trước."
    if other is not None and other.id != customer.id:
        return False, f"❌ Nhóm đã gắn cho khách <b>{html.escape(other.name)}</b>."
    current = (customer.group_chat_id or "").strip()
    if current and current != group_id:
        return False, (f"❌ Khách <b>{html.escape(customer.name)}</b> đang gắn nhóm khác "
                       f"(<code>{html.escape(current)}</code>).")
    customer.group_chat_id = group_id
    row.is_ignored = False
    db.add(AuditLog(actor=actor, action="TELEGRAM_GROUP_BOUND", entity_type="customer",
                    entity_id=str(customer.id), detail={"group_chat_id": group_id, "title": row.title}))
    db.commit()
    return True, (
        "✅ <b>ĐÃ GẮN NHÓM</b>\n\n"
        f"• Nhóm: {html.escape(row.title)} (<code>{group_id}</code>)\n"
        f"• Khách hàng: {html.escape(customer.name)}\n"
        f"• Người duyệt: {html.escape(actor)}"
    )


def set_shared_group(db: Session, group_id: str, actor: str) -> tuple[bool, str]:
    """Nhóm nhiều khách: theo dõi thành viên + nhắc đồng bộ; không gắn khách nên không nhận số dư."""
    row = db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == group_id))
    if row is None or not row.is_active:
        return False, "❌ Bot không còn trong nhóm này."
    customer = _linked_customer(db, group_id)
    if customer is not None:
        return False, f"❌ Nhóm đang gắn cho khách <b>{html.escape(customer.name)}</b>. Hãy hoàn tác trước."
    team = _team(db, group_id)
    if team is not None:
        return False, f"❌ Đây là nhóm của Team <b>{html.escape(team.name)}</b>."
    watched = [g for g in get_config(db) if g["group_chat_id"] != group_id]
    if len(watched) >= MAX_WATCHED_GROUPS:
        return False, f"❌ Đã theo dõi tối đa {MAX_WATCHED_GROUPS} nhóm."
    save_config(db, [*watched, {"group_chat_id": group_id, "title": row.title[:120], "auto_remind": True}])
    row.is_ignored = False
    db.add(AuditLog(actor=actor, action="TELEGRAM_GROUP_SHARED", entity_type="telegram_group", entity_id=group_id))
    db.commit()
    note = refresh_webhook(db)
    text = (
        "👥 <b>ĐÃ CẤU HÌNH NHÓM CHUNG (NHIỀU KHÁCH)</b>\n\n"
        f"• Tên nhóm: {html.escape(row.title)}\n"
        f"• Group ID: <code>{group_id}</code>\n"
        "• Quét username và nhắc thành viên chưa đồng bộ; không gửi số dư vào nhóm.\n"
        "• Bot cần là quản trị viên để thấy thành viên."
    )
    return True, f"{text}\n\n{html.escape(note)}" if note else text


def _unwatch(db: Session, group_id: str) -> bool:
    watched = get_config(db)
    remaining = [g for g in watched if g["group_chat_id"] != group_id]
    if len(remaining) == len(watched):
        return False
    save_config(db, remaining)
    return True


def ignore_group(db: Session, group_id: str, actor: str) -> tuple[bool, str]:
    """Nhóm nội bộ: không gắn khách, không theo dõi, không nhắc."""
    row = db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == group_id))
    if row is None:
        return False, "❌ Chưa ghi nhận nhóm này."
    customer = _linked_customer(db, group_id)
    if customer is not None:
        return False, f"❌ Nhóm đang gắn cho khách <b>{html.escape(customer.name)}</b>. Hãy hoàn tác trước."
    team = _team(db, group_id)
    if team is not None:
        return False, f"❌ Đây là nhóm của Team <b>{html.escape(team.name)}</b>."
    row.is_ignored = True
    stopped = _unwatch(db, group_id)
    db.add(AuditLog(actor=actor, action="TELEGRAM_GROUP_IGNORED", entity_type="telegram_group",
                    entity_id=group_id, detail={"stopped_watching": stopped}))
    db.commit()
    return True, f"📌 <b>ĐÃ BỎ QUA NHÓM</b>\n• {html.escape(row.title)} (<code>{group_id}</code>)"


def reset_group(db: Session, group_id: str, actor: str) -> str:
    """Gỡ liên kết khách (Customer.group_chat_id), bỏ theo dõi, bỏ cờ bỏ qua. Trả nội dung thẻ."""
    row = db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == group_id))
    unbound = []
    for customer in _active_customers(db):
        if (customer.group_chat_id or "").strip() == group_id:
            customer.group_chat_id = None
            unbound.append(customer.id)
    stopped = _unwatch(db, group_id)
    if row is not None:
        row.is_ignored = False
    db.add(AuditLog(actor=actor, action="TELEGRAM_GROUP_RESET", entity_type="telegram_group",
                    entity_id=group_id, detail={"unbound_customer_ids": unbound, "stopped_watching": stopped}))
    db.commit()
    title = html.escape(row.title) if row is not None else "Nhóm"
    return f"↩️ <b>ĐÃ HOÀN TÁC</b>\n• {title} (<code>{group_id}</code>)\nChọn lại:"


def _picker_markup(db: Session, group_id: str, page: int) -> Optional[dict[str, Any]]:
    customers = [c for c in _active_customers(db) if not (c.group_chat_id or "").strip()]
    if not customers:
        return None
    page = max(0, min(page, (len(customers) - 1) // PAGE_SIZE))
    rows = [[{"text": f"👤 {c.name}"[:60], "callback_data": f"grp_bind:{group_id}:{c.id}"}]
            for c in customers[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]]
    nav = []
    if page > 0:
        nav.append({"text": "⬅️ Trang trước", "callback_data": f"grp_pick:{group_id}:{page - 1}"})
    if (page + 1) * PAGE_SIZE < len(customers):
        nav.append({"text": "Trang sau ➡️", "callback_data": f"grp_pick:{group_id}:{page + 1}"})
    if nav:
        rows.append(nav)
    rows.append([{"text": "📌 Nhóm nội bộ / Bỏ qua", "callback_data": f"grp_ignore:{group_id}"}])
    return {"inline_keyboard": rows}


def handle_group_callback(
    db: Session, connector: TelegramBotConnector, data: str, chat_id: Any, message_id: Any, actor: str
) -> tuple[bool, str]:
    """Xử lý nút grp_*. Người gọi phải kiểm tra quyền Admin trước."""
    action, _, rest = data.partition(":")
    group_id, _, argument = rest.partition(":")
    needs_number = action in ("grp_bind", "grp_pick")
    if not re.fullmatch(r"-\d{5,20}", group_id) or (needs_number and not argument.isdigit()):
        return _reply(connector, chat_id, None, False, "❌ Dữ liệu nút không hợp lệ.")

    if action == "grp_pick":
        markup = _picker_markup(db, group_id, int(argument))
        if markup is None:
            return _reply(connector, chat_id, None, False, "Không còn khách hàng nào chưa gắn nhóm.")
        try:
            connector.edit_message_reply_markup(chat_id, message_id, markup)
        except Exception:  # noqa: BLE001
            connector.send_message(chat_id, "Chọn khách hàng để gắn nhóm:", reply_markup=markup)
        return True, "Mở danh sách khách hàng"

    if action == "grp_shared":
        ok, text = set_shared_group(db, group_id, actor)
        return _reply(connector, chat_id, message_id if ok else None, ok, text,
                      _undo_markup(group_id) if ok else None)

    if action == "grp_bind":
        ok, text = bind_group(db, group_id, int(argument), actor)
        return _reply(connector, chat_id, message_id if ok else None, ok, text,
                      _undo_markup(group_id) if ok else None)

    if action == "grp_ignore":
        ok, text = ignore_group(db, group_id, actor)
        return _reply(connector, chat_id, message_id if ok else None, ok, text,
                      _undo_markup(group_id) if ok else None)

    if db.scalar(select(TelegramGroup.id).where(TelegramGroup.group_chat_id == group_id)) is None:
        return _reply(connector, chat_id, None, False, "❌ Chưa ghi nhận nhóm này.")
    return _reply(connector, chat_id, message_id, True, reset_group(db, group_id, actor),
                  _card_markup(group_id, None))
