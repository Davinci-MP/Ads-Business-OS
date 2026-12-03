"""Manual, read-only OAuth exercise runner. State and cooldown survive restarts."""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.connectors.meta import MetaAPIError
from app.connectors.meta_review import MetaReviewConnector
from app.core.config import settings
from app.db import SessionLocal
from app.models.app_setting import AppSetting, hashed_setting_key
from app.models.customer import utcnow
from app.models.staff import StaffUser
from app.models.via import ViaProfile
from app.services.meta_review import record_call
from app.services.via_manager import decrypt_via_credentials, encrypt_via_credentials

STATE_KEY = "META_ACCESS_TIER_RUN"
READS = (("campaigns", "id,name,status"), ("adsets", "id,name,status"),
         ("ads", "id,name,status"), ("insights", "date_start,date_stop,spend,impressions,clicks"))


def read(db, key):
    row = db.get(AppSetting, key, populate_existing=True)
    return decrypt_via_credentials(row.encrypted_value) if row else {}


def save(db, key, value):
    db.merge(AppSetting(key=key, encrypted_value=encrypt_via_credentials(value)))
    db.commit()


def status(db):
    state = read(db, STATE_KEY)
    if state.get("status") == "RUNNING" and (utcnow() - datetime.fromisoformat(state["heartbeat"])).total_seconds() >= 120:
        state["status"] = "INTERRUPTED"
    total = state.get("total", 0)
    return {**state, "total": total, "successful": state.get("successful", 0),
            "failed": total - state.get("successful", 0),
            "success_rate": str((Decimal(state.get("successful", 0)) * 100 / total).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)) if total else None}


def save_oauth_token(db, via_id, token, expires_at):
    db.merge(AppSetting(key=f"META_ACCESS_OAUTH_{via_id}", encrypted_value=encrypt_via_credentials({
        "token": token, "app_id": settings.facebook_app_id,
        "expires_at": expires_at.isoformat() if expires_at else None})))


def oauth_tokens(db, via_id):
    for prefix in ("META_REVIEW_OAUTH", "META_ACCESS_OAUTH"):
        credential = read(db, f"{prefix}_{via_id}")
        expiry = credential.get("expires_at")
        try:
            if not settings.facebook_app_id or credential.get("app_id") != settings.facebook_app_id or not expiry or datetime.fromisoformat(expiry) <= utcnow():
                continue
        except (ValueError, TypeError):
            continue
        token = credential.get("token")
        if token:
            yield token


def oauth_sources(db):
    for via_id in db.scalars(select(ViaProfile.id).order_by(ViaProfile.id)).all():
        for token in oauth_tokens(db, via_id):
            yield via_id, token


def cooldown_key(token, account):
    return hashed_setting_key("META_TIER_COOLDOWN:", f"{token}:{account}")


def cooling(db, token, account):
    for target in ("*", account):
        value = read(db, cooldown_key(token, target)) or read(db, f"META_TIER_COOLDOWN:{hashlib.sha256(token.encode()).hexdigest()}:{target}")
        if value.get("until") and datetime.fromisoformat(value["until"]) > utcnow():
            return True
    return False


def cooldown(db, token, account, error):
    # Token/user throttling and invalid credentials apply across this OAuth token.
    target = "*" if error.error_code in {4, 17, 190, 613} or error.status_code in {401, 429} else account
    save(db, cooldown_key(token, target), {"until": (utcnow() + timedelta(hours=24)).isoformat(),
        "http_status": error.status_code, "code": error.error_code})


def start(db, staff_id, target=520, delay=3):
    if not any(oauth_sources(db)):
        raise ValueError("Chưa có OAuth token được xác nhận còn hạn. Kết nối Meta OAuth trước khi chạy.")
    row = db.get(AppSetting, STATE_KEY, populate_existing=True)
    previous = read(db, STATE_KEY)
    if previous.get("status") == "RUNNING" and (utcnow() - datetime.fromisoformat(previous["heartbeat"])).total_seconds() < 120:
        raise ValueError("Đang có lượt chạy. Dừng lượt hiện tại trước khi bắt đầu lại.")
    state = {"run_id": uuid4().hex, "status": "RUNNING", "total": 0, "successful": 0,
             "target": target, "delay": delay, "staff_id": staff_id, "heartbeat": utcnow().isoformat(),
             "started_at": utcnow().isoformat(), "last_account": None, "last_error": None}
    encoded = encrypt_via_credentials(state)
    if row:
        changed = db.execute(update(AppSetting).where(AppSetting.key == STATE_KEY,
            AppSetting.encrypted_value == row.encrypted_value).values(encrypted_value=encoded))
        if changed.rowcount != 1:
            db.rollback()
            raise ValueError("Lượt chạy đang được cập nhật. Tải lại để kiểm tra.")
    else:
        db.add(AppSetting(key=STATE_KEY, encrypted_value=encoded))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ValueError("Đang có lượt chạy khác.") from exc
    return state


def stop(db):
    state = read(db, STATE_KEY)
    if state.get("status") == "RUNNING":
        save(db, f"META_TIER_STOP:{state['run_id']}", {"stop": True})
    return {"requested": True}


def run(run_id, *, session_factory=SessionLocal, client_factory=httpx.Client, sleep=time.sleep):
    with session_factory() as db, client_factory(timeout=20) as client:
        state = read(db, STATE_KEY)
        if state.get("run_id") != run_id or state.get("status") != "RUNNING":
            return
        staff = db.get(StaffUser, state["staff_id"])
        if not staff or not staff.is_active or staff.role != "OWNER":
            state["status"] = "UNAUTHORIZED"
            save(db, STATE_KEY, state)
            return
        sources = {token: via_id for via_id, token in oauth_sources(db)}

        def halted():
            if read(db, STATE_KEY).get("run_id") != run_id:
                return True
            if read(db, f"META_TIER_STOP:{run_id}").get("stop"):
                state["status"] = "STOPPED"
                return True
            return state["status"] != "RUNNING" or state["total"] >= state["target"]

        def pause():
            for _ in range(int(state["delay"] * 4)):
                if halted():
                    break
                sleep(0.25)

        def request(token, operation, account="", after=None):
            if halted() or token not in oauth_tokens(db, sources[token]) or cooling(db, token, account):
                return None
            graph = MetaReviewConnector(token, client, lambda op, ok, http, code: record_call(db, staff, op, ok, http, code))
            if operation == "accounts":
                path, fields = "me/adaccounts", "id,account_id,account_status,user_tasks"
            else:
                path = f"act_{account}/{operation}"
                fields = dict(READS)[operation]
            params = {"fields": fields, "limit": "25"}
            if after:
                params["after"] = after
            if operation == "insights":
                params.update(date_preset="yesterday", level="account")
            result = None
            try:
                result = graph.request(operation, path, fields=params, shape="list")
                state["successful"] += 1
            except MetaAPIError as exc:
                cooldown(db, token, account, exc)
                state["last_error"] = {"account_id": account or None, "http_status": exc.status_code, "code": exc.error_code}
            state["total"] += 1
            state["last_account"] = account or None
            state["heartbeat"] = utcnow().isoformat()
            if state["successful"] * 100 < state["total"] * 90:
                state["status"] = "LOW_SUCCESS_RATE"
            save(db, STATE_KEY, state)
            pause()
            return graph.page(result) if result else None

        try:
            pairs = []
            seen_tokens = set()
            for token, via_id in sources.items():
                if halted():
                    break
                if token in seen_tokens:
                    continue
                seen_tokens.add(token)
                after = None
                while not halted():
                    page = request(token, "accounts", after=after)
                    if page is None:
                        break
                    for account in page["items"]:
                        account_id = str(account.get("account_id") or account.get("id", "")).removeprefix("act_")
                        if str(account.get("account_status")) == "1" and account_id.isdigit() and {"MANAGE", "ADVERTISE", "ANALYZE", "AA_ANALYZE"}.intersection(account.get("user_tasks") or []):
                            pairs.append((via_id, token, account_id))
                    after = page["next"]
                    if not after:
                        break
            while not halted():
                eligible = [(via, token, account) for via, token, account in pairs
                    if token in oauth_tokens(db, via) and not cooling(db, token, account)]
                if not eligible:
                    state["status"] = "NO_ELIGIBLE_ACCOUNTS"
                    break
                for _, token, account in eligible:
                    for operation, _ in READS:
                        if halted():
                            break
                        request(token, operation, account)
            if state["status"] == "RUNNING":
                state["status"] = "COMPLETED"
        except Exception:
            state["status"] = "FAILED"
            state["last_error"] = {"message": "Lượt chạy bị gián đoạn; kiểm tra nhật ký hệ thống."}
        finally:
            if read(db, STATE_KEY).get("run_id") == run_id:
                state["heartbeat"] = utcnow().isoformat()
                save(db, STATE_KEY, state)
