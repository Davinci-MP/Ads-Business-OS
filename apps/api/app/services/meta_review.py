"""Credentials and per-request telemetry for the official Meta review flow."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.meta_review import MARKETING, VERSION
from app.core.config import settings
from app.core.meta_write import require_meta_write, writes_enabled
from app.core.security import log_staff_action
from app.models.app_setting import AppSetting
from app.models.customer import utcnow
from app.models.staff import StaffAuditLog, StaffUser
from app.services.via_manager import decrypt_via_credentials, encrypt_via_credentials

_GRAPH_CALL = "META_REVIEW_GRAPH_CALL"
_ADS_CALL = "META_REVIEW_MARKETING_CALL"
_WINDOW_DAYS = 15
_TIER_CALLS = 500


def authorize_write(db: Session, staff: StaffUser, action: str, account: str,
                    target: str | None = None, *, target_ids: Iterable[str] | None = None) -> None:
    require_meta_write(target_ids if target_ids is not None else [account])
    log_staff_action(db, staff, "META_REVIEW_WRITE", target_account_ids=[account],
                     status_value="APPROVED", detail=f"{action}" + (f":{target}" if target else ""))
    db.commit()


def save_review_token(db: Session, via_id: int, token: str, expires_at: datetime | None) -> None:
    db.merge(AppSetting(key=f"META_REVIEW_OAUTH_{via_id}", encrypted_value=encrypt_via_credentials({
        "token": token, "app_id": settings.facebook_app_id, "expires_at": expires_at.isoformat() if expires_at else None,
    })))


def review_token(db: Session, via_id: int) -> str | None:
    record = db.get(AppSetting, f"META_REVIEW_OAUTH_{via_id}")
    if not record:
        return None
    credential = decrypt_via_credentials(record.encrypted_value)
    if not settings.facebook_app_id or credential.get("app_id") != settings.facebook_app_id:
        return None
    expires_at = credential.get("expires_at")
    if expires_at and datetime.fromisoformat(expires_at) <= utcnow():
        return None
    return credential.get("token") or None


def remove_review_token(db: Session, via_id: int) -> None:
    stored = db.get(AppSetting, f"META_REVIEW_OAUTH_{via_id}")
    if stored:
        db.delete(stored)


def record_call(db: Session, staff: StaffUser, operation: str, ok: bool, status: int | None, code: int | None) -> None:
    log_staff_action(db, staff, _ADS_CALL if operation in MARKETING else _GRAPH_CALL,
                     recipient_info=f"meta_app:{settings.facebook_app_id}", status_value="SUCCESS" if ok else "FAILED",
                     detail=json.dumps({"operation": operation, "http_status": status, "meta_code": code}))
    db.commit()


def review_health(db: Session) -> dict[str, Any]:
    app = StaffAuditLog.recipient_info == f"meta_app:{settings.facebook_app_id}"
    calls = StaffAuditLog.action_type.in_((_ADS_CALL, _GRAPH_CALL))
    conditions = (calls, app, StaffAuditLog.created_at >= utcnow() - timedelta(days=_WINDOW_DAYS))
    results = db.execute(select(StaffAuditLog.action_type, StaffAuditLog.status, func.count())
                         .where(*conditions).group_by(StaffAuditLog.action_type, StaffAuditLog.status)).all()
    ads_total = sum(count for action, _, count in results if action == _ADS_CALL)
    ads_ok = sum(count for action, status, count in results if action == _ADS_CALL and status == "SUCCESS")
    total = sum(count for _, _, count in results)
    success = sum(count for _, status, count in results if status == "SUCCESS")
    recent = db.scalars(select(StaffAuditLog.status).where(app, StaffAuditLog.action_type == _ADS_CALL,
                        StaffAuditLog.created_at >= utcnow() - timedelta(days=_WINDOW_DAYS))
                        .order_by(StaffAuditLog.id.desc()).limit(_TIER_CALLS)).all()
    recent_success = recent.count("SUCCESS")
    last = db.scalars(select(StaffAuditLog).where(calls, app, StaffAuditLog.status == "FAILED")
                      .order_by(StaffAuditLog.id.desc()).limit(1)).first()

    def percent(ok: int, calls: int) -> str | None:
        return str((Decimal(ok) * 100 / calls).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if calls else None

    return {
        "version": VERSION, "window_days": _WINDOW_DAYS,
        "total": total, "successful": success, "success_rate": percent(success, total),
        "marketing": {"total": ads_total, "successful": ads_ok, "success_rate": percent(ads_ok, ads_total),
                      "recent": {"total": len(recent), "successful": recent_success,
                                 "success_rate": percent(recent_success, len(recent))},
                      "target_met": len(recent) >= _TIER_CALLS and recent_success * 100 >= _TIER_CALLS * 85},
        "last_error": {**json.loads(last.detail), "at": last.created_at.isoformat()} if last and last.detail else None,
    }
