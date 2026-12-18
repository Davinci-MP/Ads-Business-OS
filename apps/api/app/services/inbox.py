"""Live Chat 2 chiều trên Web CRM (D-102). Phạm vi Staff dùng cùng quy tắc với read_group_history (D-098)."""
from __future__ import annotations

import base64
import binascii
import html
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update as sql_update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, TelegramDeliveryPaused
from app.core.security import is_admin_staff, log_staff_action, resolve_staff_scope
from app.models.customer import Customer, get_customer_telegram_contacts
from app.models.finance import AuditLog
from app.models.prepaid import ClientBalance
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser
from app.models.team import Team
from app.models.telegram import TelegramMessage, TopupSubmission
from app.models.via import SyncedAdAccount
from app.services import inbox_events
from app.services.customer_campaign_spend import accounts_for_customer
from app.services.inbox_events import ChatAccess
from app.services.telegram_bill_ai import sniff_image_mime
from app.services.telegram_group_history import history_groups

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_TEXT = 4000
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp"}
_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


class InboxError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


# ------------------------------------------------------------------ phạm vi

def build_access(db: Session, user: StaffUser) -> ChatAccess:
    scope = resolve_staff_scope(db, user)
    if scope["is_admin"]:
        return ChatAccess(is_admin=True)
    allowed = set(scope["customer_ids"] or [])
    teams = set(scope["team_ids"] or [])
    ids: set[str] = set()
    for gid, group in history_groups(db).items():
        complete = bool(group["customer_ids"]) and group["customer_ids"] <= allowed
        team_scope = bool(group["team_ids"]) and group["team_ids"] <= teams
        # Một Team không cấp thêm khách không liên quan trong cùng nhóm.
        if (complete or team_scope) and not (group["customer_ids"] - allowed):
            ids.add(gid)
    if allowed:
        for customer in db.scalars(select(Customer).where(Customer.id.in_(allowed))):
            ids.update(c["chat_id"] for c in get_customer_telegram_contacts(customer)
                       if c["chat_id"] and not c["chat_id"].startswith("-"))
        ids.update(db.scalars(select(TelegramMessage.chat_id).where(
            TelegramMessage.customer_id.in_(allowed), ~TelegramMessage.chat_id.startswith("-")).distinct()))
    return ChatAccess(is_admin=False, chat_ids=frozenset(ids))


def require_chat(db: Session, access: ChatAccess, chat_id: str) -> str:
    """403 khi Staff ngoài phạm vi; 404 khi Admin hỏi chat chưa từng có."""
    chat_id = str(chat_id).strip()
    if not access.allows(chat_id):
        raise InboxError(403, "Hội thoại nằm ngoài phạm vi được phân công.")
    if access.is_admin and not _chat_known(db, chat_id):
        raise InboxError(404, "Không tìm thấy hội thoại.")
    return chat_id


def _chat_known(db: Session, chat_id: str) -> bool:
    if db.scalar(select(TelegramMessage.id).where(TelegramMessage.chat_id == chat_id).limit(1)) is not None:
        return True
    if chat_id in history_groups(db):
        return True
    return any(chat_id == c["chat_id"] for cu in db.scalars(select(Customer))
               for c in get_customer_telegram_contacts(cu))


# ------------------------------------------------------------------ danh bạ

def list_contacts(db: Session, access: ChatAccess, *, q: str = "", limit: int = 300) -> dict[str, Any]:
    """Khách/nhóm đã liên kết Telegram (kể cả chưa có tin nào) trong phạm vi của người dùng."""
    limit = max(1, min(int(limit), 500))
    with_messages = set(db.scalars(select(TelegramMessage.chat_id).distinct()))
    customers = list(db.scalars(select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.name)))
    by_id = {c.id: c for c in customers}
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for customer in customers:
        for contact in get_customer_telegram_contacts(customer):
            cid = contact["chat_id"]
            if not cid or cid.startswith("-") or cid in seen or not access.allows(cid):
                continue
            seen.add(cid)
            username = contact["username"] or customer.telegram_username or None
            items.append({"chat_id": cid, "customer_id": customer.id, "customer_name": customer.name,
                          "telegram_username": username, "chat_type": "private", "group_title": None,
                          "customer_count": 1, "has_messages": cid in with_messages})
    for gid, group in history_groups(db).items():
        linked = [by_id[i] for i in sorted(group["customer_ids"]) if i in by_id]
        if gid in seen or not (linked or group["team_ids"]) or not access.allows(gid):
            continue
        seen.add(gid)
        one = linked[0] if len(linked) == 1 else None
        items.append({"chat_id": gid, "customer_id": one.id if one else None, "customer_name": one.name if one else None,
                      "telegram_username": None, "chat_type": "group", "group_title": group["title"],
                      "customer_count": len(linked), "has_messages": gid in with_messages})
    needle = q.strip().casefold().lstrip("@")
    if needle:
        def hay(i: dict[str, Any]) -> str:
            return " ".join(filter(None, [i["customer_name"], i["group_title"], i["telegram_username"], i["chat_id"],
                                          f"#{i['customer_id']}" if i["customer_id"] else None])).casefold()
        items = [i for i in items if needle in hay(i)]
    items.sort(key=lambda i: ((i["customer_name"] or i["group_title"] or "").casefold(), i["chat_type"]))
    return {"total": len(items), "items": items[:limit]}


_TELEGRAM_HINTS = (
    ("can't initiate conversation", "Khách chưa bấm /start với bot nên bot chưa thể nhắn trước. "
     "Hãy nhờ khách mở bot và bấm /start (hoặc nhắn cho bot một tin) rồi gửi lại."),
    ("blocked by the user", "Khách đã chặn bot trên Telegram nên không gửi được tin."),
    ("user is deactivated", "Tài khoản Telegram của khách đã bị vô hiệu hóa."),
    ("chat not found", "Telegram không tìm thấy chat này (Chat ID sai hoặc khách chưa từng mở bot)."),
    ("bot was kicked", "Bot đã bị xóa khỏi nhóm này nên không gửi được tin."),
    ("not a member", "Bot không còn là thành viên của nhóm này nên không gửi được tin."),
)


def explain_telegram_error(exc: Exception) -> tuple[int, str]:
    """(HTTP status, thông báo tiếng Việt). Lỗi người dùng xử lý được -> 409; còn lại 502."""
    description = (getattr(exc, "description", None) or "").lower()
    for needle, message in _TELEGRAM_HINTS:
        if needle in description:
            return 409, message
    return 502, (str(exc) or "Không gửi được tin Telegram.")[:255]


# ------------------------------------------------------------------ hiển thị

def _staff_names(db: Session, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    return {u.id: (u.full_name or u.username) for u in db.scalars(select(StaffUser).where(StaffUser.id.in_(ids)))}


def _has_image(row: TelegramMessage) -> bool:
    return bool(row.telegram_file_id and (row.media_type == "photo"
                or (row.media_type == "document" and (row.media_mime or "").startswith("image/"))))


def _clean_text(row: TelegramMessage) -> str:
    """Nhóm lưu tiền tố '[Group <tên>] ' (D-098); chỉ bỏ khi hiển thị, không sửa dữ liệu."""
    text = row.text or ""
    if row.chat_id.startswith("-") and text.startswith("[Group "):
        end = text.find("] ")
        if end > 0:
            return text[end + 2:]
    return text


def _sent_time(row: TelegramMessage) -> Optional[datetime]:
    return row.sent_at or row.created_at


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _sender_name(row: TelegramMessage, staff: dict[int, str]) -> str:
    if row.direction == "OUTBOUND":
        if row.sent_by_user_id is not None:
            return staff.get(row.sent_by_user_id) or "Nhân viên"
        return "Bot / Hệ thống"
    return row.sender_display_name or (f"@{row.sender_username or row.username}" if (row.sender_username or row.username) else "Khách")


def _customers_by_chat(db: Session) -> dict[str, list[Customer]]:
    out: dict[str, list[Customer]] = {}
    for customer in db.scalars(select(Customer)):
        for contact in get_customer_telegram_contacts(customer):
            if contact["chat_id"] and not contact["chat_id"].startswith("-"):
                out.setdefault(contact["chat_id"], []).append(customer)
    return out


def _message_preview(row: TelegramMessage, staff: dict[int, str]) -> dict[str, Any]:
    text = _clean_text(row)
    if not text.strip() and row.media_type:
        text = "[Ảnh]" if row.media_type == "photo" else f"[{row.media_type}]"
    return {"id": row.id, "text": text[:200], "direction": row.direction, "sent_at": _iso(_sent_time(row)),
            "sender_name": _sender_name(row, staff), "has_media": bool(row.media_type)}


# ------------------------------------------------------------------ danh sách

def list_conversations(db: Session, access: ChatAccess, *, q: str = "", unread_only: bool = False,
                       limit: int = 50, offset: int = 0) -> dict[str, Any]:
    limit, offset = max(1, min(int(limit), 200)), max(0, int(offset))
    last_stmt = select(func.max(TelegramMessage.id)).group_by(TelegramMessage.chat_id)
    unread_stmt = select(TelegramMessage.chat_id, func.count()).where(
        TelegramMessage.direction == "INBOUND", TelegramMessage.is_read.is_(False)).group_by(TelegramMessage.chat_id)
    read_stmt = select(TelegramMessage.chat_id, func.max(TelegramMessage.read_at)).group_by(TelegramMessage.chat_id)
    if not access.is_admin:
        scope = list(access.chat_ids)
        last_stmt = last_stmt.where(TelegramMessage.chat_id.in_(scope))
        unread_stmt = unread_stmt.where(TelegramMessage.chat_id.in_(scope))
        read_stmt = read_stmt.where(TelegramMessage.chat_id.in_(scope))
    last_ids = list(db.scalars(last_stmt))
    unread = {cid: int(n) for cid, n in db.execute(unread_stmt)}
    last_read = {cid: ts for cid, ts in db.execute(read_stmt)}
    rows = list(db.scalars(select(TelegramMessage).where(TelegramMessage.id.in_(last_ids)).order_by(TelegramMessage.id.desc())))
    staff = _staff_names(db, {r.sent_by_user_id for r in rows if r.sent_by_user_id is not None})
    groups = history_groups(db)
    private = _customers_by_chat(db)
    customers = {c.id: c for c in db.scalars(select(Customer))}
    needle = q.strip().casefold()
    items: list[dict[str, Any]] = []
    for row in rows:
        cid = row.chat_id
        is_group = cid.startswith("-")
        linked: list[Customer] = []
        if is_group:
            linked = [customers[i] for i in sorted(groups.get(cid, {}).get("customer_ids", ())) if i in customers]
            title = groups.get(cid, {}).get("title") or row.group_title or cid
        else:
            linked = private.get(cid) or ([customers[row.customer_id]] if row.customer_id in customers else [])
            title = (linked[0].name if linked else None) or row.sender_display_name or (f"@{row.username}" if row.username else cid)
        count = unread.get(cid, 0)
        if unread_only and count == 0:
            continue
        customer = linked[0] if len(linked) == 1 else None
        if needle and needle not in " ".join(filter(None, [title, customer.name if customer else "", cid, _clean_text(row)])).casefold():
            continue
        items.append({
            "chat_id": cid, "kind": "group" if is_group else "private", "title": title,
            "customer_id": customer.id if customer else None, "customer_name": customer.name if customer else None,
            "customer_count": len(linked), "last_message": _message_preview(row, staff), "unread_count": count,
            "last_read_at": _iso(last_read.get(cid)),
            "status": "AWAITING_REPLY" if row.direction == "INBOUND" else "REPLIED",
        })
    return {"total": len(items), "items": items[offset:offset + limit]}


def unread_count(db: Session, access: ChatAccess) -> dict[str, int]:
    stmt = select(TelegramMessage.chat_id, func.count()).where(
        TelegramMessage.direction == "INBOUND", TelegramMessage.is_read.is_(False)).group_by(TelegramMessage.chat_id)
    if not access.is_admin:
        stmt = stmt.where(TelegramMessage.chat_id.in_(list(access.chat_ids)))
    counts = {cid: int(n) for cid, n in db.execute(stmt)}
    return {"unread_messages": sum(counts.values()), "unread_conversations": len(counts)}


# ------------------------------------------------------------------ lịch sử

def list_messages(db: Session, access: ChatAccess, chat_id: str, *, before_id: Optional[int] = None, limit: int = 50,
                  show_bills: bool = False, after_id: Optional[int] = None) -> dict[str, Any]:
    chat_id = require_chat(db, access, chat_id)
    limit = max(1, min(int(limit), 100))
    stmt = select(TelegramMessage).where(TelegramMessage.chat_id == chat_id)
    if before_id is not None:
        stmt = stmt.where(TelegramMessage.id < int(before_id))
    if after_id is not None:  # lấy gia tăng: chỉ tin mới hơn id đã có (cập nhật realtime nhẹ)
        rows = list(db.scalars(stmt.where(TelegramMessage.id > int(after_id)).order_by(TelegramMessage.id).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = rows[:limit]
    else:
        rows = list(db.scalars(stmt.order_by(TelegramMessage.id.desc()).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = list(reversed(rows[:limit]))
    staff = _staff_names(db, {r.sent_by_user_id for r in rows if r.sent_by_user_id is not None})
    tg_ids = {r.reply_to_message_id for r in rows if r.reply_to_message_id is not None}
    quoted = {m.telegram_message_id: m for m in db.scalars(select(TelegramMessage).where(
        TelegramMessage.chat_id == chat_id, TelegramMessage.telegram_message_id.in_(tg_ids)))} if tg_ids else {}
    bills: dict[int, TopupSubmission] = {}
    if show_bills:
        mids = {r.telegram_message_id for r in rows if r.telegram_message_id is not None and _has_image(r)}
        if mids:
            bills = {b.telegram_message_id: b for b in db.scalars(select(TopupSubmission).where(
                TopupSubmission.group_chat_id == chat_id, TopupSubmission.telegram_message_id.in_(mids)))}
    out = []
    for r in rows:
        reply = None
        if r.reply_to_message_id is not None or r.reply_to_text:
            src = quoted.get(r.reply_to_message_id)
            reply = {"message_id": src.id if src else None,
                     "text": (r.reply_to_text or (_clean_text(src) if src else "") or "")[:300],
                     "sender_name": r.reply_to_sender_name or (_sender_name(src, staff) if src else None)}
        bill = bills.get(r.telegram_message_id) if r.telegram_message_id is not None else None
        out.append({
            "id": r.id, "direction": r.direction, "text": _clean_text(r), "sent_at": _iso(_sent_time(r)),
            "sender_name": _sender_name(r, staff), "sender_kind": "staff" if r.direction == "OUTBOUND" else "customer",
            "sent_by_user_id": r.sent_by_user_id, "status": r.status or "SENT", "send_error": r.send_error,
            "is_read": bool(r.is_read), "has_image": _has_image(r), "reply_to": reply,
            "bill": ({"id": bill.id, "status": bill.status, "amount": str(bill.amount) if bill.amount is not None else None,
                      "currency": bill.currency} if bill else None),
        })
    return {"chat_id": chat_id, "has_more": has_more, "messages": out}


_MAX_NOTE = 5000
_BILL_STATUS = {"PENDING", "APPROVED", "REJECTED"}


def _money(value: Any) -> Optional[str]:
    """Float/Decimal -> chuỗi Decimal 2 chữ số (ROUND_HALF_UP); None khi không có dữ liệu."""
    if value is None:
        return None
    try:
        return str(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None


def _account_row(a: SyncedAdAccount) -> dict[str, Any]:
    cap = Decimal(str(a.spend_cap)) if a.spend_cap not in (None, 0) and a.spend_cap > 0 else None
    spent = Decimal(str(a.amount_spent or 0))
    remaining = max(cap - spent, Decimal("0")) if cap is not None else None
    return {"act_id": a.act_id, "account_id": a.act_id, "name": a.name, "status": a.status_dot, "currency": a.currency,
            "spend_today": _money(a.spend_today), "total_spend": _money(a.amount_spent),
            "spend_cap": _money(cap), "spend_cap_remaining": _money(remaining)}


def sort_accounts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """LIVE lên đầu, rồi WARNING/khác, DIE cuối; trong cùng nhóm giữ thứ tự tên."""
    rank = {"LIVE": 0, "DIE": 2}
    return sorted(rows, key=lambda r: (rank.get(r["status"], 1), (r["name"] or "").casefold(), r["act_id"]))


def _channels(db: Session, access: ChatAccess, customer: Customer, groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Mọi kênh Telegram của khách mà người xem được phép mở: chat riêng (chính + phụ) và nhóm gắn với khách."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for contact in get_customer_telegram_contacts(customer):
        cid = contact["chat_id"]
        if not cid or cid.startswith("-") or cid in seen or not access.allows(cid):
            continue
        seen.add(cid)
        label = f"#{cid}" + (f" · @{contact['username']}" if contact["username"] else "")
        out.append({"chat_id": cid, "label": label, "type": "private"})
    group_ids = [gid for gid, g in groups.items() if customer.id in g["customer_ids"]]
    if customer.group_chat_id and customer.group_chat_id.startswith("-"):
        group_ids.append(customer.group_chat_id)
    for gid in group_ids:
        if gid in seen or not access.allows(gid):
            continue
        seen.add(gid)
        out.append({"chat_id": gid, "label": groups.get(gid, {}).get("title") or gid, "type": "group"})
    return out


def _bills(db: Session, customer_id: int, limit: int = 3) -> list[dict[str, Any]]:
    rows = db.scalars(select(TopupSubmission).where(
        (TopupSubmission.customer_id == customer_id) | (
            TopupSubmission.customer_id.is_(None) & (TopupSubmission.suggested_customer_id == customer_id))
    ).order_by(TopupSubmission.created_at.desc(), TopupSubmission.id.desc()).limit(limit))
    out = []
    for b in rows:
        amount = b.amount if b.amount is not None else b.ai_amount
        out.append({"id": b.id, "status": b.status if b.status in _BILL_STATUS else str(b.status),
                    "amount": str(amount) if amount is not None else None,
                    "currency": b.currency or b.ai_currency, "note": (b.bank_or_wallet or b.ai_summary or b.caption or "")[:80] or None,
                    "created_at": _iso(b.created_at), "suggested": b.customer_id is None})
    return out


def _responsible(db: Session, customer_id: int) -> list[str]:
    ids = list(db.scalars(select(StaffCustomerAssignment.staff_id).where(
        StaffCustomerAssignment.customer_id == customer_id, StaffCustomerAssignment.is_active.is_(True))))
    if not ids:
        return []
    return list(db.scalars(select(StaffMember.name).where(StaffMember.id.in_(ids), StaffMember.status == "ACTIVE").order_by(StaffMember.name)))


def _started(db: Session, customer: Customer) -> Optional[bool]:
    """Khách đã nhắn bot ở chat riêng chưa (có tin INBOUND). None khi khách chưa có chat_id riêng."""
    ids = [c["chat_id"] for c in get_customer_telegram_contacts(customer) if c["chat_id"] and not c["chat_id"].startswith("-")]
    if not ids:
        return None
    return db.scalar(select(TelegramMessage.id).where(
        TelegramMessage.chat_id.in_(ids), TelegramMessage.direction == "INBOUND").limit(1)) is not None


def conversation_detail(db: Session, access: ChatAccess, chat_id: str) -> dict[str, Any]:
    """Cột phải /inbox (D-107): vận hành, kênh Telegram, đối soát, TKQC (LIVE trước), bill gần đây, ghi chú nội bộ."""
    from app.services.app_settings import get_customer_fee_for_month
    from app.services.customer_campaign_spend import refresh_shared_meta_cache, split_customer_ids
    from app.services.spend_reconciliation import get_spend_recon_cache
    from app.services.dashboard_customer_finance import customer_sheet_month
    from app.services.reports import meta_connector_mode

    chat_id = require_chat(db, access, chat_id)
    if chat_id.startswith("-"):
        ids = history_groups(db).get(chat_id, {}).get("customer_ids", set())
    else:
        ids = {c.id for c in _customers_by_chat(db).get(chat_id, [])}
        if not ids:
            ids = {i for i in db.scalars(select(TelegramMessage.customer_id).where(
                TelegramMessage.chat_id == chat_id, TelegramMessage.customer_id.isnot(None)).distinct())}
    month = datetime.now(VN_TZ).strftime("%Y-%m")
    recon = get_spend_recon_cache(db, month=month) if ids else {}
    shared = split_customer_ids(db, list(ids)) if ids else set()  # như /customers: chi tiêu Meta chia theo Campaign
    groups = history_groups(db) if ids else {}
    teams = {t.id: t.name for t in db.scalars(select(Team))} if ids else {}
    customers = []
    for customer in db.scalars(select(Customer).where(Customer.id.in_(ids)).order_by(Customer.name)) if ids else []:
        balances = {b.currency: str(b.amount) for b in db.scalars(select(ClientBalance).where(ClientBalance.customer_id == customer.id))}
        accounts = sort_accounts([_account_row(a) for a in accounts_for_customer(db, customer.id)][:200])
        cache = recon.get(customer.id) or {}
        if customer.id in shared:
            cache = refresh_shared_meta_cache(db, customer, month, cache)
        fee = get_customer_fee_for_month(db, customer.id, month, customer.fee_rate)
        try:
            sheet_month = customer_sheet_month(db, customer, month)
        except Exception:  # một Sheet lỗi không được làm hỏng cột phải
            sheet_month = {"period": month, "monthly_spend": None, "budget_balance": None,
                           "source": "Sheet khách xem", "status": "READ_ERROR"}
        customers.append({
            "id": customer.id, "name": customer.name, "telegram_username": customer.telegram_username,
            "team_id": customer.team_id, "team_name": teams.get(customer.team_id),
            "responsible_staff": _responsible(db, customer.id),
            "allow_bot_inbox": bool(customer.allow_bot_inbox), "bot_started": _started(db, customer),
            "channels": _channels(db, access, customer, groups),
            "balances": balances,
            "finance": {"month": month, "balances": balances, "fee_percent": str((Decimal(str(fee)) * 100).normalize()),
                        "meta_spend": cache.get("meta_spend_vnd") or cache.get("meta_spend"),
                        "report_spend": cache.get("sheet_spend_vnd") or cache.get("sheet_spend"),
                        "meta_error": cache.get("meta_error"), "report_error": cache.get("sheet_error"), "currency": "VND",
                        "monthly_spend": sheet_month["monthly_spend"], "budget_balance": sheet_month["budget_balance"],
                        "sheet_status": sheet_month["status"], "sheet_source": sheet_month["source"],
                        "meta_mode": meta_connector_mode(db)},
            "customer_sheet_url": customer.public_sheet_url,
            "internal_sheet_url": customer.internal_sheet_url,
            "recent_bills": _bills(db, customer.id),
            "internal_note": customer.internal_note or "",
            "ad_accounts": accounts,
            "live_accounts": sum(1 for a in accounts if a["status"] == "LIVE"),
            "die_accounts": sum(1 for a in accounts if a["status"] == "DIE"),
        })
    return {"chat_id": chat_id, "kind": "group" if chat_id.startswith("-") else "private", "customers": customers}


def save_internal_note(db: Session, user: StaffUser, customer_id: int, note: str) -> dict[str, Any]:
    """Lưu ghi chú nội bộ (chỉ DB, không gửi Telegram). Admin: mọi khách; Staff: khách trong resolve_staff_scope."""
    scope = resolve_staff_scope(db, user)
    if not scope["is_admin"] and customer_id not in set(scope["customer_ids"] or []):
        raise InboxError(403, "Khách nằm ngoài phạm vi được phân công.")
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise InboxError(404, "Không tìm thấy khách hàng.")
    note = (note or "").strip()
    if len(note) > _MAX_NOTE:
        raise InboxError(422, f"Ghi chú tối đa {_MAX_NOTE} ký tự.")
    before = customer.internal_note or ""
    customer.internal_note = note or None
    db.add(AuditLog(actor=user.username, action="INBOX_NOTE_SAVE", entity_type="customer", entity_id=str(customer_id),
                    detail={"length_before": len(before), "length_after": len(note)}))
    log_staff_action(db, user, "INBOX_NOTE_SAVE", recipient_info=str(customer_id), detail=f"length={len(note)}")
    db.commit()
    return {"customer_id": customer_id, "internal_note": note}


# ------------------------------------------------------------------ đọc / gửi

def mark_read(db: Session, access: ChatAccess, user: StaffUser, chat_id: str) -> int:
    chat_id = require_chat(db, access, chat_id)
    now = datetime.now(timezone.utc)
    result = db.execute(sql_update(TelegramMessage).where(
        TelegramMessage.chat_id == chat_id, TelegramMessage.direction == "INBOUND", TelegramMessage.is_read.is_(False)
    ).values(is_read=True, read_at=now, read_by_user_id=user.id))
    db.commit()
    if result.rowcount:
        inbox_events.broker.publish({"type": "read", "chat_id": chat_id, "by_user_id": user.id})
    return int(result.rowcount or 0)


def _decode_image(b64: Optional[str], mime: Optional[str]) -> tuple[bytes, str]:
    try:
        data = base64.b64decode((b64 or "").split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError):
        raise InboxError(422, "Ảnh không hợp lệ (base64).") from None
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise InboxError(422, "Ảnh trống hoặc vượt 5MB.")
    sniffed = sniff_image_mime(data)
    if sniffed not in IMAGE_MIMES:
        raise InboxError(422, "Chỉ hỗ trợ ảnh JPEG, PNG hoặc WebP.")
    return data, sniffed


def send_message(db: Session, access: ChatAccess, user: StaffUser, connector: TelegramBotConnector, chat_id: str, *,
                 text: str = "", reply_to_message_id: Optional[int] = None,
                 image_base64: Optional[str] = None, image_mime: Optional[str] = None) -> dict[str, Any]:
    chat_id = require_chat(db, access, chat_id)
    text = (text or "").strip()
    if len(text) > MAX_TEXT:
        raise InboxError(422, "Tin nhắn quá dài (tối đa 4000 ký tự).")
    image: Optional[tuple[bytes, str]] = _decode_image(image_base64, image_mime) if image_base64 else None
    if not text and image is None:
        raise InboxError(422, "Cần nội dung hoặc ảnh để gửi.")
    quoted = None
    if reply_to_message_id is not None:
        quoted = db.scalar(select(TelegramMessage).where(TelegramMessage.id == int(reply_to_message_id),
                                                         TelegramMessage.chat_id == chat_id))
        if quoted is None:
            raise InboxError(422, "Tin được trả lời không thuộc hội thoại này.")
    tg_reply = quoted.telegram_message_id if quoted is not None else None
    customer_id = quoted.customer_id if quoted is not None else None
    if customer_id is None:
        ids = {c.id for c in _customers_by_chat(db).get(chat_id, [])} if not chat_id.startswith("-") else set()
        customer_id = next(iter(ids)) if len(ids) == 1 else None
    staff_name = user.full_name or user.username
    row = TelegramMessage(
        chat_id=chat_id, customer_id=customer_id, direction="OUTBOUND", text=text, is_read=True,
        sent_by_user_id=user.id, sender_display_name=staff_name, sender_role="staff", sent_at=datetime.now(timezone.utc),
        reply_to_message_id=tg_reply, reply_to_text=_clean_text(quoted)[:500] if quoted else None,
        reply_to_sender_name=_sender_name(quoted, _staff_names(db, {quoted.sent_by_user_id} - {None})) if quoted else None,
        media_type="photo" if image else None, media_mime=image[1] if image else None, status="SENT")
    error: Optional[str] = None
    error_status = 502
    response: dict[str, Any] = {}
    try:
        if image:
            response = connector.send_photo_upload(chat_id, image[0], filename=f"inbox.{_EXT[image[1]]}", mime=image[1],
                                                   caption=html.escape(text) if text else None, reply_to_message_id=tg_reply)
        else:
            response = connector.send_message(chat_id, html.escape(text), reply_to_message_id=tg_reply)
    except (TelegramAPIError, TelegramDeliveryPaused) as exc:
        error_status, error = explain_telegram_error(exc)
    row.status = "FAILED" if error else "SENT"
    row.send_error = error
    if not error:
        row.telegram_message_id = response.get("message_id") if isinstance(response.get("message_id"), int) else None
        row.telegram_file_id = response.get("file_id") if image else None
    # Đã thao tác trả lời -> các tin khách của hội thoại coi như đã xử lý (không cộng dồn lịch sử, chỉ đổi cờ đọc).
    now = datetime.now(timezone.utc)
    if not error:
        db.execute(sql_update(TelegramMessage).where(
            TelegramMessage.chat_id == chat_id, TelegramMessage.direction == "INBOUND", TelegramMessage.is_read.is_(False)
        ).values(is_read=True, read_at=now, read_by_user_id=user.id))
    for attempt in range(2):
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
            break
        except IntegrityError:  # (chat_id, telegram_message_id) trùng, ví dụ mock: lưu không kèm id Telegram
            row.telegram_message_id = None
    db.add(AuditLog(actor=user.username, action="INBOX_SEND_FAILED" if error else "INBOX_SEND", entity_type="telegram_chat",
                    entity_id=chat_id, detail={"message_id": row.id, "has_image": bool(image), "length": len(text),
                                               "status": row.status}))
    log_staff_action(db, user, "INBOX_SEND", recipient_info=chat_id, status_value="FAILED" if error else "SUCCESS",
                     detail=f"message_id={row.id}")
    db.commit()
    event = inbox_events.message_event(row, staff_name)
    event["status"] = row.status
    inbox_events.broker.publish(event)
    if error:
        raise InboxError(error_status, error)
    return {"id": row.id, "chat_id": chat_id, "telegram_message_id": row.telegram_message_id, "status": row.status}


# ------------------------------------------------------------------ ảnh

def load_image(db: Session, access: ChatAccess, connector: TelegramBotConnector, message_id: int) -> tuple[bytes, str]:
    row = db.get(TelegramMessage, int(message_id))
    if row is None:
        raise InboxError(404, "Không tìm thấy tin nhắn.")
    require_chat(db, access, row.chat_id)
    if not _has_image(row):
        raise InboxError(404, "Tin nhắn không có ảnh.")
    try:
        data = connector.download_file(row.telegram_file_id)
    except TelegramAPIError:
        raise InboxError(502, "Không tải được ảnh từ Telegram.") from None
    if not data:
        raise InboxError(404, "Ảnh không còn khả dụng.")
    mime = sniff_image_mime(data)
    if mime not in IMAGE_MIMES | {"image/gif"}:
        raise InboxError(415, "Tệp không phải ảnh được hỗ trợ.")
    return data, mime
