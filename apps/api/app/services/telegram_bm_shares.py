"""Customer-group proposals; only a verified human approval enters the existing BM workflow."""
import hashlib
import json
import re
import secrets
import unicodedata
from datetime import timedelta
from html import escape
from types import SimpleNamespace

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.security import log_staff_action
from app.db import SessionLocal
from app.models.customer import Customer, utcnow, get_customer_telegram_contacts
from app.models.ad_account import AdAccount, AdAccountAssignment
from app.models.finance import TelegramOutbox
from app.models.staff import StaffMember, StaffUser
from app.models.team import Team, StaffTeamAssignment
from app.models.telegram import TelegramActivityLog
from app.models.telegram_bm_share import TelegramBmShareProposal as Proposal
from app.models.via import SyncedAdAccount
from app.services import bm_shares
from app.services.app_settings import telegram_delivery_paused
from app.connectors.telegram import TelegramAPIError, TelegramDeliveryPaused
from app.connectors.meta import MetaAPIError

EMAIL = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", re.I)
IDS = re.compile(r"(?<![\w@/.:-])(?:act_)?[0-9]{1,32}(?![\w@/.:-])", re.I)
PENDING = "PENDING_ADMIN_APPROVAL"
OUTBOX = "TG_SHARE_PENDING"


def parse_request(text):
    folded = "".join(c for c in unicodedata.normalize("NFD", text.lower().replace("đ", "d")) if not unicodedata.combining(c))
    if not re.search(r"\b(share|chia se|cap lai|cap quyen|moi mail|add mail|them mail|gui loi moi)\b", folded):
        return None
    emails = list(dict.fromkeys(e.casefold() for e in EMAIL.findall(text)))
    if not emails:
        return None
    ids = list(dict.fromkeys(value.lower().removeprefix("act_") for value in IDS.findall(EMAIL.sub(" ", text))))
    return (emails[0] if len(emails) == 1 and len(emails[0]) <= 254 else None), ids


def bound_customer(db, chat_id):
    cid = str(chat_id).strip()
    if not re.fullmatch(r"-[0-9]+", cid):
        return None
    customers = db.scalars(select(Customer).where(Customer.is_active.is_(True))).all()
    matches = {c.id: c for c in customers if str(c.group_chat_id or "").strip() == cid
               or any(contact["chat_id"] == cid for contact in get_customer_telegram_contacts(c))}
    teams = db.scalars(select(Team).where(Team.group_chat_id == cid, Team.is_active.is_(True))).all()
    if len(teams) > 1:
        return None
    for team in teams:
        members = [c for c in customers if c.team_id == team.id]
        if len(members) != 1:
            return None
        matches[members[0].id] = members[0]
    return next(iter(matches.values())) if len(matches) == 1 else None


def owned_accounts(db, customer_id, ids):
    rows = db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_(ids + [f"act_{i}" for i in ids]))).all()
    grouped = {}
    for account in rows:
        grouped.setdefault(account.act_id.removeprefix("act_"), []).append(account)
    canonical = db.scalars(select(AdAccount).where(AdAccount.meta_ad_account_id.in_(ids + [f"act_{i}" for i in ids]))).all()
    conflicts = set()
    for account in canonical:
        if account.status != "ACTIVE" or db.scalar(select(AdAccountAssignment.id).where(
                AdAccountAssignment.ad_account_id == account.id, AdAccountAssignment.valid_to.is_(None),
                AdAccountAssignment.customer_id != customer_id).limit(1)):
            conflicts.add(account.meta_ad_account_id.removeprefix("act_"))
    return {aid: matches[0] for aid, matches in grouped.items() if aid not in conflicts and len(matches) == 1
            and matches[0].customer_id == customer_id and matches[0].account_status == 1
            and matches[0].status_dot == "LIVE" and str(matches[0].owner_bm_id or matches[0].bm_id or "").isdigit()}


def approval_actor(db, sender_id, customer, telegram):
    uid = str(sender_id or "")
    if not uid.isdigit() or int(uid) <= 0:
        return None
    members = db.scalars(select(StaffMember).where(StaffMember.telegram_chat_id == uid)).all()
    if members:
        if len(members) != 1 or members[0].status != "ACTIVE":
            return None
        member = members[0]
        user = db.get(StaffUser, member.user_id) if member.user_id else None
        if not user or not user.is_active:
            return None
        if user.role in {"OWNER", "ADMIN"}:
            return user
        team = db.get(Team, customer.team_id) if customer.team_id else None
        if user.role == "STAFF_OPS" and team and team.is_active and db.scalar(select(StaffTeamAssignment.id).where(
            StaffTeamAssignment.staff_id == member.id, StaffTeamAssignment.team_id == team.id,
            StaffTeamAssignment.is_active.is_(True), StaffTeamAssignment.manage_full_team.is_(True))):
            return user
        return None
    return None


def recipient(db, customer, telegram):
    admin = str(telegram.admin_chat_id or "").strip()
    if re.fullmatch(r"-?[0-9]+", admin) and int(admin):
        return admin
    if customer.team_id:
        members = db.scalars(select(StaffMember).join(StaffTeamAssignment, StaffTeamAssignment.staff_id == StaffMember.id)
            .where(StaffTeamAssignment.team_id == customer.team_id, StaffTeamAssignment.is_active.is_(True),
                   StaffTeamAssignment.manage_full_team.is_(True)).order_by(StaffMember.id)).all()
        for member in members:
            if approval_actor(db, member.telegram_chat_id, customer, telegram):
                return str(member.telegram_chat_id)
    return None


def markup(row):
    return {"inline_keyboard": [[{"text": "✅ Duyệt gửi Email BM", "callback_data": f"bms:a:{row.id}:{row.nonce}"},
                                  {"text": "❌ Từ chối", "callback_data": f"bms:r:{row.id}:{row.nonce}"}]]}


def card(row, customer):
    p = row.payload
    text = (f"📩 <b>Duyệt Share TKQC #{row.id}</b>\nKhách: {escape(customer.name[:60])}\n"
            f"Nhóm: {escape(p['group_title'][:60])}\nNgười nhắn: {escape(p['sender_label'][:60])}\n"
            f"Email BM: {escape(row.email)}\nHợp lệ: {' '.join(p['matched_ids'])}")
    if p["rejected_ids"]:
        text += "\n⚠️ Bị loại (không thuộc khách/không còn hợp lệ): " + " ".join(p["rejected_ids"])
    return text


def queue(db, row, kind, text, *, keyboard=None, customer=None, group_chat_id=None):
    if row and kind in row.notice_ids:
        return
    envelope = {"proposal_id": row.id if row else None, "kind": kind, "text": text, "keyboard": keyboard,
                "customer_id": row.customer_id if row else customer.id, "group_chat_id": row.group_chat_id if row else group_chat_id}
    chat = row.admin_chat_id if row and kind.startswith("admin") else (row.group_chat_id if row else group_chat_id)
    if not chat:
        return
    outbox = TelegramOutbox(chat_id=str(chat), message=json.dumps(envelope, ensure_ascii=False), status=OUTBOX)
    db.add(outbox); db.flush()
    if row:
        row.notice_ids = {**row.notice_ids, kind: outbox.id}


def log_update(db, update_id, chat_id, action, proposal_id=None):
    try:
        with db.begin_nested():
            db.add(TelegramActivityLog(update_id=str(update_id) if update_id is not None else None, chat_id=str(chat_id),
                command=action, response_summary=f"proposal:{proposal_id}" if proposal_id else action))
            db.flush()
    except IntegrityError:
        pass


def receive(db, message, update_id, telegram):
    parsed = parse_request(message.get("text") or "")
    if parsed is None:
        return None
    chat = message.get("chat") or {}; sender = message.get("from") or {}
    customer = bound_customer(db, chat.get("id"))
    if (chat.get("type") not in {"group", "supergroup"} or not customer or sender.get("is_bot")
            or message.get("sender_chat") or not str(sender.get("id") or "").isdigit()):
        return {"status": "ignored", "chat_id": chat.get("id")}
    email, ids = parsed
    if not email or not ids or len(ids) > 50:
        log_update(db, update_id, chat["id"], "GROUP_BM_SHARE_INVALID")
        queue(db, None, "group_invalid", "Vui lòng gửi một email BM và tối đa 50 ID TKQC mỗi yêu cầu.", customer=customer, group_chat_id=chat["id"])
        db.commit(); deliver(db, telegram)
        return {"status": "rejected", "chat_id": chat["id"]}
    owned = owned_accounts(db, customer.id, ids)
    matched = [i for i in ids if i in owned]; rejected = [i for i in ids if i not in owned]
    if not matched:
        log_update(db, update_id, chat["id"], "GROUP_BM_SHARE_NO_MATCH")
        queue(db, None, "group_invalid", "Không tìm thấy TKQC hợp lệ đang gán cho khách hàng của nhóm này.", customer=customer, group_chat_id=chat["id"])
        db.commit(); deliver(db, telegram)
        return {"status": "rejected", "chat_id": chat["id"]}
    key = hashlib.sha256(json.dumps([customer.id, email, sorted(matched)]).encode()).hexdigest()
    existing = db.scalar(select(Proposal).where(Proposal.dedupe_key == key).with_for_update())
    if existing and existing.created_at > utcnow() - timedelta(minutes=10):
        log_update(db, update_id, chat["id"], "GROUP_BM_SHARE_DUPLICATE", existing.id); db.commit()
        return {"status": "duplicate", "proposal_id": existing.id, "chat_id": chat["id"]}
    if existing:
        existing.dedupe_key = None; db.flush()
    row = Proposal(customer_id=customer.id, group_chat_id=str(chat["id"]), sender_id=str(sender["id"]), email=email,
        nonce=secrets.token_hex(8), dedupe_key=key, payload={"group_title": chat.get("title") or str(chat["id"]),
            "sender_label": "@" + sender["username"] if sender.get("username") else sender.get("first_name") or str(sender["id"]),
            "requested_ids": ids, "matched_ids": matched, "rejected_ids": rejected, "share_requests": {}})
    try:
        db.add(row); db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Proposal).where(Proposal.dedupe_key == key))
        if not existing:
            raise
        return {"status": "duplicate", "proposal_id": existing.id, "chat_id": chat["id"]}
    row.admin_chat_id = recipient(db, customer, telegram)
    queue(db, row, "admin_card", card(row, customer), keyboard=markup(row))
    ack = f"Đã tiếp nhận yêu cầu share {len(matched)} TKQC về email {escape(email)}, đang chờ Admin xác nhận."
    if rejected:
        ack += "\nID bị loại: " + " ".join(rejected)
    queue(db, row, "group_ack", ack)
    log_update(db, update_id, chat["id"], "GROUP_BM_SHARE_REQUEST", row.id)
    db.commit(); deliver(db, telegram)
    return {"status": "pending_admin_approval", "proposal_id": row.id, "chat_id": chat["id"]}


def handle_callback(db, callback, update_id, telegram):
    data = str(callback.get("data") or "")
    match = re.fullmatch(r"bms:([ar]):([0-9]+):([0-9a-f]{16})", data)
    msg = callback.get("message") or {}; chat_id = (msg.get("chat") or {}).get("id")
    row = db.get(Proposal, int(match[2]), populate_existing=True) if match else None
    sender = callback.get("from") or {}
    customer = db.get(Customer, row.customer_id) if row else None
    actor = approval_actor(db, sender.get("id"), customer, telegram) if customer and not sender.get("is_bot") else None
    valid_card = (row and secrets.compare_digest(row.nonce, match[3]) and str(chat_id) == row.admin_chat_id
                  and str(msg.get("message_id")) == row.admin_message_id)
    if not actor or not valid_card:
        telegram.answer_callback_query(callback.get("id"), "Không có quyền duyệt hoặc thẻ duyệt không hợp lệ.")
        if chat_id:
            log_update(db, update_id, chat_id, "GROUP_BM_SHARE_UNAUTHORIZED"); db.commit()
        return {"status": "rejected", "chat_id": chat_id}
    if telegram_delivery_paused(db):
        return {"status": "paused", "chat_id": chat_id}
    if row.status not in {PENDING, "BLOCKED"}:
        telegram.answer_callback_query(callback.get("id"), "Yêu cầu đã được xử lý hoặc đang xử lý.")
        return {"status": "duplicate", "chat_id": chat_id, "proposal_id": row.id}
    telegram.answer_callback_query(callback.get("id"), "Đang kiểm tra yêu cầu…")
    decision = "REJECTED" if match[1] == "r" else "PROCESSING"
    if decision == "PROCESSING":
        try:
            current = bound_customer(db, row.group_chat_id)
            if not current or current.id != row.customer_id:
                raise PermissionError("Nhóm không còn liên kết duy nhất với khách hàng của đề xuất.")
            accounts = owned_accounts(db, row.customer_id, row.payload["matched_ids"])
            if not row.payload["matched_ids"] or len(accounts) != len(row.payload["matched_ids"]):
                raise PermissionError("TKQC đã đổi khách/trạng thái; cần gửi lại yêu cầu để đối chiếu.")
            for aid, acc in accounts.items():
                bm_shares.guard([aid, acc.owner_bm_id or acc.bm_id])
        except PermissionError as exc:
            blocked = db.execute(update(Proposal).where(Proposal.id == row.id, Proposal.status.in_([PENDING, "BLOCKED"]))
                .values(status="BLOCKED"))
            if blocked.rowcount != 1:
                db.rollback()
                return {"status": "duplicate", "proposal_id": row.id, "chat_id": chat_id}
            row.payload = {**row.payload, "error": str(exc)}
            queue(db, row, "admin_blocked", card(row, customer) + "\n⛔ " + escape(str(exc)), keyboard=markup(row))
            log_update(db, update_id, chat_id, "GROUP_BM_SHARE_BLOCKED", row.id); db.commit(); deliver(db, telegram)
            return {"status": "blocked", "proposal_id": row.id, "chat_id": chat_id}
    claimed = db.execute(update(Proposal).where(Proposal.id == row.id, Proposal.status.in_([PENDING, "BLOCKED"]))
        .values(status=decision, approved_by=actor.id, approved_telegram_id=str(sender["id"]), decided_at=utcnow()))
    db.commit()
    if claimed.rowcount != 1:
        return {"status": "duplicate", "proposal_id": row.id, "chat_id": chat_id}
    db.refresh(row)
    results = []; links = dict(row.payload["share_requests"])
    if decision == "PROCESSING":
        for aid in row.payload["matched_ids"]:
            try:
                acc = accounts[aid]
                payload = SimpleNamespace(customer_id=row.customer_id, ad_account_id=aid,
                    business_id=str(acc.owner_bm_id or acc.bm_id), share_mode="email", target_value=row.email,
                    tasks=["ADVERTISE", "ANALYZE"])
                request = bm_shares.create(db, payload, actor)
                links[aid] = request.id
                row.payload = {**row.payload, "share_requests": links}; db.commit()
                if request.status != "ASSIGNED":
                    with bm_shares.share_connector(db, request, actor) as graph:
                        request = bm_shares.process(db, request.id, graph)
                good = request.status == "ASSIGNED" or (request.status == "PENDING_ACCEPT" and request.phase == "INVITED" and not request.error_code)
                results.append((aid, request.status if good else "FAILED", request.error_message))
            except (PermissionError, ValueError, MetaAPIError) as exc:
                db.rollback(); db.refresh(row)
                results.append((aid, "FAILED", str(exc)))
        successes = [r for r in results if r[1] != "FAILED"]
        row.status = "APPROVED" if len(successes) == len(results) else "PARTIAL" if successes else "FAILED"
        failures = [aid for aid, state, _ in results if state == "FAILED"]
        if failures:
            group_text = f"Yêu cầu tới {escape(row.email)} có lỗi ở TKQC: {' '.join(failures)}. CSKH đang kiểm tra; chưa xác nhận hoàn tất."
        elif any(state == "PENDING_ACCEPT" for _, state, _ in results):
            group_text = f"📩 Lời mời tới {escape(row.email)} đã được Meta xác nhận. Vui lòng Accept mail; hệ thống sẽ tự cấp TKQC: {' '.join(row.payload['matched_ids'])}."
        else:
            group_text = f"✅ Đã cấp quyền TKQC {' '.join(row.payload['matched_ids'])} cho {escape(row.email)}; email đã có trong BM nên không cần mời lại."
        detail = f"Kết quả: {row.status}; hoàn tất {len(successes)}/{len(results)} TKQC."
        first_error = next((error for _, _, error in results if error), None)
        if first_error:
            detail += "\n" + escape(first_error[:150])
    else:
        group_text = f"Admin đã từ chối yêu cầu share TKQC tới {escape(row.email)}. Vui lòng liên hệ CSKH nếu cần hỗ trợ."
        detail = "Đã từ chối."
    label = escape(actor.full_name or actor.username)
    heading = "Đã từ chối bởi" if decision == "REJECTED" else "Đã duyệt bởi"
    row.payload = {**row.payload, "results": results}
    queue(db, row, "admin_decision", card(row, customer) + f"\n<b>{heading} {label}</b>\n" + detail, keyboard={"inline_keyboard": []})
    queue(db, row, "group_result", group_text)
    log_staff_action(db, actor, "TELEGRAM_BM_SHARE_DECISION", detail=f"proposal:{row.id}:{row.status}", target_account_ids=row.payload["matched_ids"])
    log_update(db, update_id, chat_id, "GROUP_BM_SHARE_DECISION", row.id)
    db.commit(); deliver(db, telegram)
    return {"status": row.status.lower(), "proposal_id": row.id, "chat_id": chat_id}


def deliver(db, telegram):
    if telegram_delivery_paused(db) or (telegram.mode == "mock" and settings.app_env != "local"):
        return 0
    sent = 0
    for outbox in db.scalars(select(TelegramOutbox).where(TelegramOutbox.status == OUTBOX).order_by(TelegramOutbox.id).limit(20)).all():
        claim = db.execute(update(TelegramOutbox).where(TelegramOutbox.id == outbox.id, TelegramOutbox.status == OUTBOX).values(status="SENDING"))
        db.commit()
        if claim.rowcount != 1:
            continue
        envelope = json.loads(outbox.message)
        proposal = db.get(Proposal, envelope["proposal_id"], populate_existing=True) if envelope["proposal_id"] else None
        kind = envelope["kind"]
        customer = db.get(Customer, envelope["customer_id"]) if kind.startswith("admin") else bound_customer(db, envelope["group_chat_id"])
        if not customer or customer.id != envelope["customer_id"]:
            outbox.status = "CANCELLED"; db.commit(); continue
        if kind.startswith("admin") and recipient(db, customer, telegram) != outbox.chat_id:
            outbox.status = "CANCELLED"; db.commit(); continue
        if kind == "admin_blocked" and proposal.status != "BLOCKED":
            outbox.status = "CANCELLED"; db.commit(); continue
        if kind in {"group_ack", "admin_card"} and proposal and proposal.status not in {PENDING, "BLOCKED"}:
            outbox.status = "CANCELLED"; db.commit(); continue
        try:
            if kind.startswith("admin") and kind != "admin_card":
                telegram.edit_message_text(outbox.chat_id, proposal.admin_message_id, envelope["text"], reply_markup=envelope["keyboard"])
            else:
                result = telegram.send_message(outbox.chat_id, envelope["text"], reply_markup=envelope["keyboard"])
                if kind == "admin_card":
                    message_id = result.get("message_id")
                    if not message_id:
                        raise TelegramAPIError("Chưa xác nhận message_id của thẻ duyệt; không tự gửi lặp.")
                    proposal.admin_message_id = str(message_id)
            outbox.status = "SENT"; outbox.sent_at = utcnow(); sent += 1
        except TelegramDeliveryPaused:
            outbox.status = OUTBOX; db.commit(); break
        except (TelegramAPIError, httpx.HTTPError):
            outbox.status = "FAILED"; outbox.attempts += 1
            outbox.last_error = "Telegram chưa xác nhận kết quả; không tự gửi lặp để tránh spam."
        db.commit()
    return sent


def run_group_share_notifications():
    from app.services.telegram_bot import get_configured_telegram_connector
    with SessionLocal() as db:
        telegram = get_configured_telegram_connector(db)
        for row in db.scalars(select(Proposal).where(Proposal.status == PENDING, Proposal.admin_chat_id.is_(None)).limit(20)).all():
            customer = bound_customer(db, row.group_chat_id)
            if customer and customer.id == row.customer_id:
                row.admin_chat_id = recipient(db, customer, telegram)
                queue(db, row, "admin_card", card(row, customer), keyboard=markup(row))
        db.commit()
        return deliver(db, telegram)
