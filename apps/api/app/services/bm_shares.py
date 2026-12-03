"""Durable BM invitation workflow; no external mutation is assumed successful."""
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from html import escape
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import IntegrityError

from app.connectors.meta import MetaAPIError
from app.connectors.meta_bm_share import MetaBmShareConnector, meta_error_message, safe_invite_link
from app.connectors.meta_review import MetaReviewConnector
from app.connectors.telegram import TelegramAPIError, TelegramDeliveryPaused
from app.core.config import settings
from app.core.meta_write import require_meta_write, writes_enabled
from app.core.security import log_staff_action
from app.db import SessionLocal
from app.models.ad_account import AdAccount, AdAccountAssignment
from app.models.app_setting import AppSetting
from app.models.bm_share import BmShareRequest
from app.models.customer import Customer, utcnow
from app.models.finance import TelegramOutbox
from app.models.staff import StaffUser
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.accounts import assign_account, AccountError
from app.services.app_settings import get_customer_fee_for_month
from app.services.meta_review import record_call, review_token
from app.services.task_dispatcher import get_verified_customer
from app.services.via_manager import encrypt_via_credentials, decrypt_via_credentials


def writes_allowed(target_ids=None):
    return writes_enabled(target_ids)


def guard(target_ids=None):
    if not writes_allowed():
        raise PermissionError("Ghi Meta đang bị khóa theo cấu hình máy chủ hoặc môi trường chỉ đọc.")
    if target_ids is not None:
        require_meta_write(target_ids)


def request_target_ids(db, row):
    account = db.get(AdAccount, row.ad_account_id)
    return [account.meta_ad_account_id, row.business_id if row.share_mode == "email" else row.target_value]


@contextmanager
def share_connector(db, row, staff):
    via = db.get(ViaProfile, row.via_id)
    token = review_token(db, row.via_id) if via else None
    if not token and via and via.token_status == "ACTIVE":
        token = via.access_token
    if not token:
        raise ValueError("VIA chưa có token hợp lệ. Kiểm tra OAuth/Token của BM nguồn.")
    events = []
    with httpx.Client(timeout=20) as client:
        try:
            yield MetaBmShareConnector(MetaReviewConnector(token, client, lambda *event: events.append(event)))
        finally:
            for event in events:
                record_call(db, staff, *event)


def serialize(db, row):
    account = db.get(AdAccount, row.ad_account_id)
    return {name: getattr(row, name) for name in (
        "id", "customer_id", "business_id", "share_mode", "target_value", "role", "tasks", "business_user_id",
        "invite_link", "status", "error_code", "error_message", "attempts", "created_by", "created_at", "updated_at", "completed_at")
    } | {"ad_account_id": account.meta_ad_account_id.removeprefix("act_"), "via_id": row.via_id}


def _ownership(db, row, *, lock=False):
    account = db.scalar(select(AdAccount).where(AdAccount.id == row.ad_account_id).with_for_update()) if lock else db.get(AdAccount, row.ad_account_id)
    customer = db.get(Customer, row.customer_id)
    plain = account.meta_ad_account_id.removeprefix("act_")
    synced_rows = db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([plain, f"act_{plain}"]))).all()
    synced = synced_rows[0] if len(synced_rows) == 1 else None
    if not customer or not customer.is_active or not synced:
        raise ValueError("Không tìm thấy khách hoạt động hoặc TKQC đồng bộ.")
    if account.status != "ACTIVE":
        raise ValueError("TKQC trong CRM không còn ACTIVE; không tự cấp quyền mới.")
    if synced.customer_id not in (None, row.customer_id) or db.scalar(select(AdAccountAssignment.id).where(
        AdAccountAssignment.ad_account_id == account.id, AdAccountAssignment.valid_to.is_(None),
        AdAccountAssignment.customer_id != row.customer_id).limit(1)):
        raise ValueError("TKQC đang được gán cho khách khác; không tự chuyển chủ.")
    return account, customer, synced


def create(db, payload, staff):
    guard([payload.ad_account_id, payload.business_id if payload.share_mode == "email" else payload.target_value])
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    account_id = payload.ad_account_id.removeprefix("act_")
    synced_rows = db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([account_id, f"act_{account_id}"]))).all()
    synced = synced_rows[0] if len(synced_rows) == 1 else None
    if not synced:
        raise ValueError("Không tìm thấy ID TKQC trong danh sách đồng bộ.")
    account = db.scalar(select(AdAccount).where(AdAccount.meta_ad_account_id.in_([account_id, f"act_{account_id}"])).with_for_update())
    if account is None:
        account = AdAccount(meta_ad_account_id=f"act_{account_id}", name=synced.name,
            business_manager_id=synced.bm_id, timezone_name=synced.timezone_name or "Asia/Ho_Chi_Minh", status="ACTIVE")
        db.add(account); db.flush()
    key = sha256(f"{account_id}:{payload.share_mode}:{payload.target_value}".encode()).hexdigest()
    existing = db.scalar(select(BmShareRequest).where(BmShareRequest.active_key == key))
    if existing:
        if existing.customer_id != payload.customer_id or existing.tasks != payload.tasks or existing.business_id != payload.business_id:
            raise ValueError("Đã có yêu cầu đang hoạt động với khách/quyền khác. Thu hồi yêu cầu cũ trước.")
        db.commit()
        return existing
    other = db.scalar(select(BmShareRequest.id).where(BmShareRequest.ad_account_id == account.id,
        BmShareRequest.active_key.is_not(None), BmShareRequest.customer_id != payload.customer_id).limit(1))
    if other:
        raise ValueError("TKQC đang được giữ cho yêu cầu của khách khác.")
    row = BmShareRequest(customer_id=payload.customer_id, ad_account_id=account.id, via_id=synced.via_profile_id,
        business_id=payload.business_id, share_mode=payload.share_mode, target_value=payload.target_value,
        tasks=payload.tasks, role="EMPLOYEE", created_by=staff.id, active_key=key)
    db.add(row); db.flush()
    _ownership(db, row)
    log_staff_action(db, staff, "CREATE_BM_SHARE", target_account_ids=[account_id], detail=f"request:{row.id}:{row.share_mode}")
    db.commit()
    return row


def _notice(db, row, customer, assigned):
    field = "assigned_outbox_id" if assigned else "pending_outbox_id"
    if getattr(row, field):
        return
    chat = str(customer.telegram_chat_id or "").strip()
    verified = get_verified_customer(db, chat, customer.telegram_username)
    if not chat.isdigit() or int(chat) <= 0 or not verified or verified.id != customer.id:
        return
    account = db.get(AdAccount, row.ad_account_id).meta_ad_account_id.removeprefix("act_")
    message = (f"✅ Đã cấp TKQC <code>{account}</code> cho {escape(customer.name)}." if assigned else
        f"📩 {escape(customer.name)}, vui lòng kiểm tra email <b>{escape(row.target_value)}</b> và Accept lời mời BM để nhận TKQC <code>{account}</code>.")
    if not assigned and row.invite_link:
        message += f"\n{escape(row.invite_link)}"
    outbox = TelegramOutbox(chat_id=chat, message=message, status="BM_SHARE_PENDING")
    db.add(outbox); db.flush()
    setattr(row, field, outbox.id)


def _email_lock(db, business, target):
    key = "BM_SHARE_EMAIL:" + sha256(f"{business}:{target}".encode()).hexdigest()
    existing = db.get(AppSetting, key, populate_existing=True)
    current = decrypt_via_credentials(existing.encrypted_value) if existing else {}
    if current.get("until") and current["until"] > utcnow().isoformat():
        return None
    encoded = encrypt_via_credentials({"owner": uuid4().hex, "until": (utcnow() + timedelta(minutes=15)).isoformat()})
    if existing:
        changed = db.execute(update(AppSetting).where(AppSetting.key == key,
            AppSetting.encrypted_value == existing.encrypted_value).values(encrypted_value=encoded))
        if changed.rowcount != 1:
            db.rollback(); return None
    else:
        db.add(AppSetting(key=key, encrypted_value=encoded))
    try:
        db.commit()
    except IntegrityError:
        db.rollback(); return None
    return key, encoded


def _assigned(db, row, customer, synced, account):
    account, customer, synced = _ownership(db, row, lock=True)
    previous = db.scalar(select(AdAccountAssignment).where(AdAccountAssignment.ad_account_id == account.id,
        AdAccountAssignment.customer_id == customer.id, AdAccountAssignment.valid_to.is_(None)))
    assignment = assign_account(db, customer.id, account.id, actor=f"staff:{row.created_by}")
    row.assignment_created = previous is None
    row.assignment_id = assignment.id
    synced.customer_id = customer.id
    if synced.service_fee_rate is None:
        month = utcnow().astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
        synced.service_fee_rate = get_customer_fee_for_month(db, customer.id, month, customer.fee_rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    row.status = "ASSIGNED"; row.completed_at = utcnow(); row.error_code = row.error_message = None
    _notice(db, row, customer, True)


def process(db, request_id, graph, *, revoke=False):
    guard()
    row = db.get(BmShareRequest, request_id, populate_existing=True)
    if not row:
        raise ValueError("Không tìm thấy yêu cầu chia sẻ.")
    guard(request_target_ids(db, row))
    if row.status == "REVOKED" or (row.status in {"EXPIRED", "ASSIGNED"} and not revoke):
        return row
    claimed = db.execute(update(BmShareRequest).where(BmShareRequest.id == row.id,
        BmShareRequest.status == row.status,
        or_(BmShareRequest.processing_at.is_(None), BmShareRequest.processing_at < utcnow() - timedelta(minutes=15)))
        .values(processing_at=utcnow(), attempts=BmShareRequest.attempts + 1))
    db.commit()
    if claimed.rowcount != 1:
        return db.get(BmShareRequest, request_id, populate_existing=True)
    lock = None
    try:
        db.refresh(row)
        if not revoke and row.created_at + timedelta(hours=72) <= utcnow():
            row.status = "EXPIRED"
            if row.phase != "ASSIGN_ATTEMPTED":
                row.active_key = None
            row.completed_at = utcnow(); db.commit(); return row
        account = db.get(AdAccount, row.ad_account_id)
        act = account.meta_ad_account_id.removeprefix("act_")
        graph.assert_account(act, row.business_id, live=not revoke)
        if revoke:
            shared_grant = db.scalar(select(BmShareRequest.id).where(
                BmShareRequest.ad_account_id == row.ad_account_id, BmShareRequest.id != row.id,
                BmShareRequest.status == "ASSIGNED", BmShareRequest.share_mode == row.share_mode,
                BmShareRequest.business_user_id == row.business_user_id,
                BmShareRequest.target_value == row.target_value if row.share_mode == "partner_bm" else True).limit(1)) if row.business_user_id or row.share_mode == "partner_bm" else None
            if not shared_grant and (row.share_mode == "partner_bm" or row.business_user_id):
                graph.revoke(act, row.share_mode, row.business_user_id if row.share_mode == "email" else row.target_value)
            row.status = "REVOKED"; row.active_key = None; row.completed_at = utcnow()
            remaining = db.scalar(select(BmShareRequest.id).where(BmShareRequest.ad_account_id == row.ad_account_id,
                BmShareRequest.customer_id == row.customer_id, BmShareRequest.id != row.id,
                BmShareRequest.status == "ASSIGNED").limit(1))
            owned = db.scalar(select(BmShareRequest.id).where(BmShareRequest.assignment_id == row.assignment_id,
                BmShareRequest.assignment_created.is_(True)).limit(1)) if row.assignment_id else None
            assignment = db.get(AdAccountAssignment, row.assignment_id) if row.assignment_id else None
            if not remaining and owned and assignment and assignment.valid_to is None:
                synced = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([act, f"act_{act}"])))
                if synced and synced.customer_id == row.customer_id:
                    synced.customer_id = None
                    assignment.valid_to = utcnow()
            row.error_code = None
            row.error_message = ("Quyền Meta còn được giữ bởi yêu cầu đã cấp khác của cùng TKQC." if shared_grant else
                "Đã dừng theo dõi; lời mời BM chưa Accept vẫn cần quản lý trong Meta Business Settings." if not row.business_user_id and row.share_mode == "email" else None)
        else:
            account, customer, synced = _ownership(db, row, lock=True)
            if row.share_mode == "partner_bm":
                graph.partner(act, row.target_value, row.tasks)
                _assigned(db, row, customer, synced, account)
            else:
                lock = _email_lock(db, row.business_id, row.target_value)
                if not lock:
                    return row
                user = graph.find_email(row.business_id, row.target_value)
                if user:
                    row.business_user_id = str(user["id"])
                    account, customer, synced = _ownership(db, row, lock=True)
                    row.phase = "ASSIGN_ATTEMPTED"; db.commit()
                    graph.assign(act, row.business_id, row.business_user_id, row.tasks)
                    _assigned(db, row, customer, synced, account)
                else:
                    pending = graph.find_email(row.business_id, row.target_value, pending=True)
                    prior_invite = db.scalar(select(BmShareRequest.id).where(
                        BmShareRequest.business_id == row.business_id, BmShareRequest.target_value == row.target_value,
                        BmShareRequest.share_mode == "email", BmShareRequest.phase != "NEW",
                        BmShareRequest.created_at > utcnow() - timedelta(hours=72)).limit(1))
                    if pending is None and not prior_invite:
                        row.phase = "INVITE_ATTEMPTED"; db.commit()
                        invitation = graph.invite(row.business_id, row.target_value)
                        row.phase = "INVITED"
                        row.invite_link = safe_invite_link(invitation.get("invite_link")); db.commit()
                        pending = graph.find_email(row.business_id, row.target_value, pending=True)
                    if pending:
                        row.invite_link = safe_invite_link(pending.get("invite_link")) or row.invite_link
                    row.phase = "INVITED" if pending or row.phase == "INVITED" else "INVITE_ATTEMPTED"
                    row.status = "PENDING_ACCEPT"
                    row.error_code = row.error_message = None
                    if not pending and row.phase == "INVITE_ATTEMPTED":
                        row.error_code = "INVITE_UNCONFIRMED"
                        row.error_message = "Chưa xác nhận được lời mời trước đó trên Meta. Không tự gửi lại để tránh trùng; kiểm tra Business Settings."
                    _notice(db, row, customer, False)
        row.updated_at = utcnow()
        log_staff_action(db, db.get(StaffUser, row.created_by), "BM_SHARE_STATUS", target_account_ids=[act], detail=f"request:{row.id}:{row.status}")
        db.commit()
    except (MetaAPIError, ValueError, AccountError) as exc:
        row.status = "FAILED" if row.status != "ASSIGNED" else row.status
        row.error_code = str(exc.error_code or exc.status_code or "META_UNKNOWN") if isinstance(exc, MetaAPIError) else "VALIDATION"
        row.error_message = meta_error_message(exc) if isinstance(exc, MetaAPIError) else str(exc)
        if isinstance(exc, MetaAPIError) and exc.status_code in {400, 401, 403} and row.phase == "INVITE_ATTEMPTED":
            row.phase = "NEW"
        db.commit()
    finally:
        row.processing_at = None
        if lock:
            db.execute(update(AppSetting).where(AppSetting.key == lock[0], AppSetting.encrypted_value == lock[1])
                       .values(encrypted_value=encrypt_via_credentials({})))
        db.commit()
    return row


def deliver_share_notices(db, notifier=None):
    from app.services.app_settings import telegram_delivery_paused
    from app.services.telegram_bot import get_configured_telegram_connector
    if telegram_delivery_paused(db):
        return 0
    notifier = notifier or get_configured_telegram_connector(db)
    if notifier.mode == "mock" and settings.app_env != "local":
        return 0
    sent = 0
    rows = db.scalars(select(TelegramOutbox).where(TelegramOutbox.status == "BM_SHARE_PENDING")
                      .order_by(TelegramOutbox.id).limit(5)).all()
    for outbox in rows:
        claim = db.execute(update(TelegramOutbox).where(TelegramOutbox.id == outbox.id,
            TelegramOutbox.status == "BM_SHARE_PENDING").values(status="SENDING"))
        db.commit()
        if claim.rowcount != 1:
            continue
        request = db.scalar(select(BmShareRequest).where(or_(BmShareRequest.pending_outbox_id == outbox.id,
                                                              BmShareRequest.assigned_outbox_id == outbox.id)))
        customer = db.get(Customer, request.customer_id) if request else None
        verified = get_verified_customer(db, str(customer.telegram_chat_id or ""), customer.telegram_username) if customer else None
        expected = "PENDING_ACCEPT" if request and request.pending_outbox_id == outbox.id else "ASSIGNED"
        if not verified or verified.id != request.customer_id or str(customer.telegram_chat_id) != outbox.chat_id or request.status != expected:
            outbox.status = "CANCELLED"; db.commit(); continue
        try:
            notifier.send_message(outbox.chat_id, outbox.message)
            outbox.status = "SENT"; outbox.sent_at = utcnow(); outbox.last_error = None
            sent += 1
        except TelegramDeliveryPaused:
            outbox.status = "BM_SHARE_PENDING"
            db.commit(); break
        except (TelegramAPIError, httpx.HTTPError):
            outbox.status = "FAILED"; outbox.attempts += 1
            outbox.last_error = "Telegram chưa xác nhận nhận tin; không tự gửi lặp để tránh spam."
        db.commit()
    return sent


def run_pending_shares(session=None, *, connector_factory=share_connector, notifier=None):
    if not writes_allowed():
        return {"status": "READ_ONLY", "checked": 0}
    own = session is None
    db = session or SessionLocal()
    checked = 0
    try:
        query = select(BmShareRequest.id).join(AdAccount, AdAccount.id == BmShareRequest.ad_account_id).where(
            BmShareRequest.status == "PENDING_ACCEPT",
            or_(BmShareRequest.processing_at.is_(None), BmShareRequest.processing_at < utcnow() - timedelta(minutes=15)))
        allowed = settings.meta_write_allowlist
        if allowed:
            query = query.where(or_(AdAccount.meta_ad_account_id.in_(allowed | {f"act_{i}" for i in allowed}),
                (BmShareRequest.share_mode == "email") & BmShareRequest.business_id.in_(allowed),
                (BmShareRequest.share_mode == "partner_bm") & BmShareRequest.target_value.in_(allowed)))
        ids = db.scalars(query.order_by(BmShareRequest.updated_at, BmShareRequest.id).limit(50)).all()
        for request_id in ids:
            row = db.get(BmShareRequest, request_id)
            if row.created_at + timedelta(hours=72) <= utcnow():
                process(db, row.id, None)
                checked += 1
                continue
            staff = db.get(StaffUser, row.created_by)
            if not staff or not staff.is_active or staff.role not in {"OWNER", "ADMIN", "STAFF_OPS"}:
                continue
            try:
                with connector_factory(db, row, staff) as graph:
                    process(db, row.id, graph)
                checked += 1
            except PermissionError:
                db.rollback()
                continue
            except (ValueError, MetaAPIError):
                db.rollback()
                row = db.get(BmShareRequest, request_id)
                row.error_code = "CONNECTION"; row.error_message = "Không mở được kết nối Meta. Kiểm tra token của VIA nguồn."
                db.commit()
        sent = deliver_share_notices(db, notifier)
        return {"status": "OK", "checked": checked, "notified": sent}
    finally:
        if own:
            db.close()
