"""Durable BM invitation workflow; no external mutation is assumed successful."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from html import escape
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import or_, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.connectors.meta import MetaAPIError
from app.connectors.meta_bm_share import BmShareValidationError, MetaBmShareConnector, meta_error_message, meta_error_tags, safe_invite_link
from app.connectors.meta_review import MetaReviewConnector
from app.connectors.telegram import TelegramAPIError, TelegramDeliveryPaused
from app.core.config import settings
from app.core.meta_write import require_meta_write, writes_enabled
from app.core.security import log_staff_action
from app.db import SessionLocal
from app.models.ad_account import AdAccount, AdAccountAssignment
from app.models.app_setting import AppSetting, hashed_setting_key
from app.models.bm_share import BmShareRequest
from app.models.customer import Customer, utcnow
from app.models.finance import TelegramOutbox
from app.models.staff import StaffUser
from app.models.via import SyncedAdAccount, SyncedBM, ViaProfile
from app.services.accounts import assign_account, AccountError
from app.services.app_settings import get_customer_fee_for_month
from app.services.meta_review import record_call, review_token
from app.services.task_dispatcher import get_verified_customer
from app.services.via_manager import encrypt_via_credentials, decrypt_via_credentials, parse_holder_via_ids


def can_revoke_locally(row):
    return row.status in {"PENDING_ACCEPT", "FAILED"} and row.assignment_id is None and row.assigned_outbox_id is None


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
def share_connector(db, row, staff, *, revoke=False):
    guard(request_target_ids(db, row))
    account = db.get(AdAccount, row.ad_account_id)
    aid = account.meta_ad_account_id.removeprefix("act_")
    synced = db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([aid, f"act_{aid}"]))).first()
    related = {row.via_id}
    assets = db.scalars(select(SyncedBM).where(SyncedBM.bm_id == row.business_id)).all()
    for asset in assets + ([synced] if synced else []):
        related.update(parse_holder_via_ids(asset.holder_via_ids_json, asset.via_profile_id))
    vias = db.scalars(select(ViaProfile).where(ViaProfile.token_status == "ACTIVE").order_by(ViaProfile.id)).all()
    vias = sorted((v for v in vias if v.uid_live_status != "DIE"), key=lambda v: (v.id not in related, v.id != row.via_id, v.id))
    candidates = []
    for via in vias:
        try:
            token = review_token(db, via.id)
        except (ValueError, TypeError):
            token = None
        if token:
            candidates.append((via, "OAuth", token))
    # Preserve the existing per-request manual Token backup; do not broaden it to unrelated VIAs.
    fallback = db.get(ViaProfile, row.via_id)
    if fallback and fallback.token_status == "ACTIVE" and fallback.uid_live_status != "DIE" and fallback.access_token:
        candidates.append((fallback, "Token dự phòng", fallback.access_token))
    if not candidates:
        raise BmShareValidationError("NO_TOKEN", f"TKQC {aid}, BM nguồn={row.business_id}: không có VIA OAuth ACTIVE hoặc Token dự phòng hợp lệ (VIA yêu cầu #{row.via_id}).")
    events = []
    failures = []; seen = set(); chosen = None
    with httpx.Client(timeout=20) as client:
        try:
            for via, source, token in candidates:
                if token in seen:
                    continue
                seen.add(token)
                graph = MetaBmShareConnector(MetaReviewConnector(token, client, lambda *event: events.append(event)))
                try:
                    if not revoke:
                        if source == "OAuth":
                            graph.assert_oauth_access(row.business_id)
                        graph.assert_account(aid, row.business_id)
                except (ValueError, MetaAPIError) as exc:
                    message = f"{meta_error_message(exc)} {meta_error_tags(exc)}." if isinstance(exc, MetaAPIError) else str(exc)
                    code = str(exc.error_code or exc.status_code or "META_ACCESS") if isinstance(exc, MetaAPIError) else getattr(exc, "code", "META_ACCESS")
                    failures.append((code, f"VIA #{via.id} ({source}): {message}"))
                    if isinstance(exc, MetaAPIError) and (exc.status_code == 429 or exc.error_code in {4, 17, 32, 613, 80004, 80009} or exc.status_code is None):
                        break
                    continue
                chosen = graph
                row.via_id = via.id
                log_staff_action(db, staff, "BM_SHARE_TOKEN_SELECTED", target_account_ids=[aid], detail=f"request:{row.id}:via:{via.id}:{source}:business:{row.business_id}")
                db.commit()
                break
            if chosen is None:
                details = " | ".join(message for _, message in failures[:5])
                db_bm = synced.bm_id if synced else None
                owner = synced.owner_bm_id if synced else None
                raise BmShareValidationError(failures[0][0] if failures else "NO_TOKEN",
                    f"TKQC {aid}, BM nguồn={row.business_id}, BM DB={db_bm or 'chưa có'}, BM sở hữu DB={owner or 'chưa có'}: không tìm thấy token đủ quyền sau {len(seen)} ứng viên. {details}")
            yield chosen
        except SQLAlchemyError as exc:
            db.rollback()
            raise BmShareValidationError("DATABASE_ERROR", "Không lưu được yêu cầu chia sẻ vào DB; đã rollback. Kiểm tra cấu hình database trước khi thử lại.") from exc
        finally:
            if not db.is_active:
                db.rollback()
            for event in events:
                record_call(db, staff, *event)


def serialize(db, row):
    account = db.get(AdAccount, row.ad_account_id)
    return {name: getattr(row, name) for name in (
        "id", "customer_id", "business_id", "share_mode", "target_value", "role", "tasks", "business_user_id",
        "invite_link", "status", "error_code", "error_message", "attempts", "created_by", "created_at", "updated_at", "completed_at")
    } | {"ad_account_id": account.meta_ad_account_id.removeprefix("act_"), "via_id": row.via_id,
         "backup_available": row.status == "FAILED" and row.phase in {"NEW", "ASSIGN_ATTEMPTED"}
         and row.error_code in {"10", "190", "200", "283", "401", "403", "MISSING_SCOPES", "BM_ACCESS"}}


def _ownership(db, row, *, lock=False):
    account = db.scalar(select(AdAccount).where(AdAccount.id == row.ad_account_id).with_for_update()) if lock else db.get(AdAccount, row.ad_account_id)
    customer = db.get(Customer, row.customer_id)
    plain = account.meta_ad_account_id.removeprefix("act_")
    synced_rows = db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([plain, f"act_{plain}"]))).all()
    synced = synced_rows[0] if len(synced_rows) == 1 else None
    if not customer or not customer.is_active or not synced:
        raise ValueError("Không tìm thấy khách hoạt động hoặc TKQC đồng bộ.")
    if account.status != "ACTIVE":
        raise BmShareValidationError("CRM_ACCOUNT_STATUS", f"TKQC {plain}: status CRM={account.status}; không tự cấp quyền mới khi CRM không ACTIVE.")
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
    existing = db.scalar(select(BmShareRequest).where(BmShareRequest.active_key == key).with_for_update())
    if existing:
        now = utcnow()
        if (existing.status == "PENDING_ACCEPT" and existing.created_at + timedelta(hours=72) > now
                or existing.processing_at and existing.processing_at + timedelta(minutes=15) > now):
            db.commit()
            return existing
        existing.active_key = None
        if existing.status == "PENDING_ACCEPT":
            existing.status = "EXPIRED"
            existing.completed_at = now
        db.flush()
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
    message = (f"✅ Đã cấp quyền truy cập Meta cho TKQC <code>{account}</code> cho {escape(customer.name)}." if assigned else
        f"📩 {escape(customer.name)}, vui lòng kiểm tra email <b>{escape(row.target_value)}</b> và Accept lời mời BM để nhận TKQC <code>{account}</code>.")
    if not assigned and row.invite_link:
        message += f"\n{escape(row.invite_link)}"
    outbox = TelegramOutbox(chat_id=chat, message=message, status="BM_SHARE_PENDING")
    db.add(outbox); db.flush()
    setattr(row, field, outbox.id)


def _email_lock(db, business, target):
    key = hashed_setting_key("BM_SHARE_EMAIL:", f"{business}:{target}")
    legacy = db.get(AppSetting, "BM_SHARE_EMAIL:" + sha256(f"{business}:{target}".encode()).hexdigest(), populate_existing=True)
    previous = decrypt_via_credentials(legacy.encrypted_value) if legacy else {}
    if previous.get("until") and previous["until"] > utcnow().isoformat():
        return None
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
    existing_assignment = db.scalar(select(AdAccountAssignment.id).where(AdAccountAssignment.ad_account_id == account.id,
        AdAccountAssignment.valid_to.is_(None)).limit(1))
    # Meta access does not transfer an existing debt owner or alter their fee/assignment.
    if synced.customer_id is None and existing_assignment is None:
        assignment = assign_account(db, customer.id, account.id, actor=f"staff:{row.created_by}")
        row.assignment_created = True
        row.assignment_id = assignment.id
        synced.customer_id = customer.id
        if synced.service_fee_rate is None:
            month = utcnow().astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
            synced.service_fee_rate = get_customer_fee_for_month(db, customer.id, month, customer.fee_rate).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    row.status = "ASSIGNED"; row.completed_at = utcnow(); row.error_code = row.error_message = None
    row.active_key = None
    _notice(db, row, customer, True)


def process(db, request_id, graph, *, revoke=False):
    guard()
    row = db.get(BmShareRequest, request_id, populate_existing=True)
    if not row:
        raise ValueError("Không tìm thấy yêu cầu chia sẻ.")
    guard(request_target_ids(db, row))
    if row.status == "REVOKED" or (row.status in {"EXPIRED", "ASSIGNED"} and not revoke):
        return row
    # Local cancellation must not wait for a lease left behind by a timed-out worker.
    if not (revoke and can_revoke_locally(row)):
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
        if revoke and can_revoke_locally(row):
            verified = None
            row.status = "REVOKED"; row.active_key = None; row.completed_at = utcnow()
            row.processing_at = None
            row.error_code = None
            row.error_message = ("Đã dừng theo dõi; lời mời BM chưa Accept vẫn cần quản lý trong Meta Business Settings."
                                 if row.share_mode == "email" else None)
        else:
            cached = getattr(graph, "last_verified", None)
            if revoke:
                verified = None
            elif isinstance(cached, dict) and cached.get("_key") == (act, row.business_id):
                verified = cached
            else:
                verified = graph.assert_account(act, row.business_id, live=not revoke)
            if isinstance(verified, dict) and verified.get("warnings"):
                log_staff_action(db, db.get(StaffUser, row.created_by), "BM_SHARE_PRECHECK_WARNING",
                    target_account_ids=[act], detail=f"request:{row.id}:business:{row.business_id}:" + " | ".join(verified["warnings"]))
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
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        user_fut = pool.submit(graph.find_email, row.business_id, row.target_value)
                        pending_fut = pool.submit(graph.find_email, row.business_id, row.target_value, pending=True)
                        user = user_fut.result()
                        pending = None if user else pending_fut.result()
                    if user:
                        row.business_user_id = str(user["id"])
                        account, customer, synced = _ownership(db, row, lock=True)
                        row.phase = "ASSIGN_ATTEMPTED"; db.commit()
                        graph.assign(act, row.business_id, row.business_user_id, row.tasks)
                        _assigned(db, row, customer, synced, account)
                    else:
                        prior_invite = db.scalar(select(BmShareRequest.id).where(
                            BmShareRequest.business_id == row.business_id, BmShareRequest.target_value == row.target_value,
                            BmShareRequest.share_mode == "email", BmShareRequest.phase != "NEW",
                            BmShareRequest.created_at > utcnow() - timedelta(hours=72)).limit(1))
                        invite_id = None
                        invite_link = None
                        if pending is None and not prior_invite:
                            row.phase = "INVITE_ATTEMPTED"; db.commit()
                            invitation = graph.invite(row.business_id, row.target_value)
                            invitation = invitation if isinstance(invitation, dict) else {}
                            invite_id = str(invitation.get("id") or invitation.get("pending_user_id") or invitation.get("business_user_id") or "").strip() or None
                            invite_link = safe_invite_link(invitation.get("invite_link"))
                            if invite_id or invite_link:
                                row.phase = "INVITED"
                                row.business_user_id = invite_id
                                row.invite_link = invite_link
                                db.commit()
                            pending = graph.find_email(row.business_id, row.target_value, pending=True)
                        if pending:
                            invite_id = str(pending.get("id") or "").strip() or invite_id
                            invite_link = safe_invite_link(pending.get("invite_link")) or invite_link
                        if invite_id or invite_link:
                            row.business_user_id = invite_id or row.business_user_id
                            row.invite_link = invite_link or row.invite_link
                            row.phase = "INVITED"
                            row.status = "PENDING_ACCEPT"
                            row.error_code = row.error_message = None
                            _notice(db, row, customer, False)
                        else:
                            row.status = "FAILED"
                            if row.phase == "INVITE_ATTEMPTED" and prior_invite:
                                row.error_code = "INVITE_UNCONFIRMED"
                                row.error_message = "Chưa xác nhận được lời mời trước đó trên Meta. Không tự gửi lại để tránh trùng; kiểm tra Business Settings."
                            else:
                                row.phase = "NEW"
                                row.error_code = "META_INVITE_EMPTY"
                                row.error_message = f"VIA #{row.via_id}, TKQC {act}, BM nguồn={row.business_id}: Meta trả HTTP 2xx nhưng không có id lời mời hoặc invite_link."
        if isinstance(verified, dict) and str(verified.get("owner_business_id") or "").isdigit():
            synced_rows = db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([act, f"act_{act}"]))).all()
            if len(synced_rows) == 1:
                synced = synced_rows[0]
                synced.owner_bm_id = verified["owner_business_id"]
                if not synced.bm_id:
                    synced.bm_id = row.business_id
            if not account.business_manager_id:
                account.business_manager_id = row.business_id
        row.updated_at = utcnow()
        log_staff_action(db, db.get(StaffUser, row.created_by), "BM_SHARE_STATUS", target_account_ids=[act], detail=f"request:{row.id}:{row.status}")
        db.commit()
    except (MetaAPIError, ValueError, AccountError, httpx.HTTPError) as exc:
        row.status = "FAILED" if row.status != "ASSIGNED" else row.status
        if isinstance(exc, MetaAPIError):
            row.error_code = str(exc.error_code or exc.status_code or "META_UNKNOWN")
            if exc.status_code in {401, 403} and exc.error_code not in {10, 190, 200, 283}:
                row.error_code = str(exc.status_code)
            row.error_message = f"VIA #{row.via_id}, TKQC {act}, BM nguồn={row.business_id}: {meta_error_message(exc)} {meta_error_tags(exc)}."
            if exc.status_code in {400, 401, 403} and row.phase == "INVITE_ATTEMPTED":
                row.phase = "NEW"
        elif isinstance(exc, httpx.HTTPError):
            row.error_code = "META_TIMEOUT" if isinstance(exc, httpx.TimeoutException) else "META_HTTP_ERROR"
            row.error_message = f"VIA #{row.via_id}, TKQC {act}, BM nguồn={row.business_id}: Meta API lỗi kết nối/timeout ({type(exc).__name__}): {exc}"
        else:
            row.error_code = getattr(exc, "code", "VALIDATION")
            row.error_message = str(exc)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    finally:
        if not db.is_active:
            db.rollback()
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


def deliver_share_notices_background():
    """Deliver queued BM share Telegram notices asynchronously after HTTP response."""
    with SessionLocal() as db:
        try:
            return deliver_share_notices(db)
        except Exception:
            db.rollback()
            return 0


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
            except (ValueError, MetaAPIError) as exc:
                db.rollback()
                row = db.get(BmShareRequest, request_id)
                row.error_code = getattr(exc, "code", "CONNECTION")
                row.error_message = meta_error_message(exc) if isinstance(exc, MetaAPIError) else str(exc)
                db.commit()
        sent = deliver_share_notices(db, notifier)
        return {"status": "OK", "checked": checked, "notified": sent}
    finally:
        if own:
            db.close()
