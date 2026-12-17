"""Xác thực nhân sự bằng token HMAC, không phụ thuộc thư viện JWT bên ngoài."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import json
import logging
import secrets
import time
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.access import (
    CLIENT_KEY_ROUTES,
    PUBLIC_ROUTES,
    SELF_AUTHENTICATED_ROUTES,
    is_local_bypass,
    route_matches,
    authorized_client_key,
)
from app.core.config import settings
from app.db import get_db
from app.models.staff import StaffAuditLog, StaffUser, hash_password, verify_password

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False)
_local_signing_key = secrets.token_bytes(32)
_cached_db_signing_key: bytes | None = None
_STAFF_AUTH_SECRET_SETTING_KEY = "staff_auth_signing_secret"


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _load_or_create_db_signing_key(db: Session | None = None) -> bytes:
    global _cached_db_signing_key
    if _cached_db_signing_key is not None:
        return _cached_db_signing_key
    try:
        from app.db import SessionLocal
        from app.models.app_setting import AppSetting
        from app.services.via_manager import decrypt_via_credentials, encrypt_via_credentials

        own_session = db is None
        session = db or SessionLocal()
        try:
            row = session.get(AppSetting, _STAFF_AUTH_SECRET_SETTING_KEY)
            if row is not None and row.encrypted_value:
                data = decrypt_via_credentials(row.encrypted_value)
                secret_str = str(data.get("secret") or "").strip() if isinstance(data, dict) else ""
                if secret_str:
                    _cached_db_signing_key = secret_str.encode("utf-8")
                    return _cached_db_signing_key
            generated = secrets.token_urlsafe(48)
            enc = encrypt_via_credentials({"secret": generated})
            if row is None:
                session.add(AppSetting(key=_STAFF_AUTH_SECRET_SETTING_KEY, encrypted_value=enc, updated_by="system"))
            else:
                row.encrypted_value = enc
                row.updated_by = "system"
            session.commit()
            _cached_db_signing_key = generated.encode("utf-8")
            return _cached_db_signing_key
        finally:
            if own_session:
                session.close()
    except Exception as exc:
        if settings.app_env != "local":
            # Key ngẫu nhiên sẽ làm token vô hiệu giữa các process/lần khởi động: từ chối rõ ràng.
            logger.error("Không nạp được khóa ký phiên từ DB; hãy đặt ADSOS_STAFF_AUTH_SECRET.", exc_info=True)
            raise HTTPException(503, "Máy chủ chưa sẵn sàng xác thực. Liên hệ quản trị viên.") from exc
        logger.warning(
            "Dùng khóa ký tạm cho process này (token mất hiệu lực khi khởi động lại). Đặt ADSOS_STAFF_AUTH_SECRET.",
            exc_info=True,
        )
        _cached_db_signing_key = _local_signing_key
        return _cached_db_signing_key


def _signing_key() -> bytes:
    configured = settings.staff_auth_secret.strip()
    if configured:
        return configured.encode("utf-8")
    return _load_or_create_db_signing_key()


def create_access_token(subject: str | int, expires_delta: int | None = None, *, token_version: int = 1) -> str:
    lifetime = expires_delta or settings.staff_access_token_expires_minutes * 60
    payload = _b64encode(
        json.dumps(
            {"sub": str(subject), "tv": int(token_version or 1), "exp": int(time.time()) + lifetime},
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signature = _b64encode(hmac.new(_signing_key(), payload.encode("ascii"), hashlib.sha256).digest())
    return f"{payload}.{signature}"


def _token_claims(token: str) -> tuple[int, int]:
    try:
        payload, supplied_signature = token.split(".", 1)
        expected_signature = _b64encode(
            hmac.new(_signing_key(), payload.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(supplied_signature, expected_signature):
            raise ValueError
        data = json.loads(_b64decode(payload))
        if int(data["exp"]) <= int(time.time()):
            raise ValueError
        return int(data["sub"]), int(data.get("tv", 1))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Phiên đăng nhập không hợp lệ hoặc đã hết hạn.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_current_staff(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> StaffUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bạn chưa đăng nhập.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    subject_id, token_version = _token_claims(credentials.credentials)
    user = db.get(StaffUser, subject_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Tài khoản nhân sự không còn hoạt động.")
    current_version = int(getattr(user, "token_version", 1) or 1)
    if token_version != current_version:
        raise HTTPException(status_code=401, detail="Phiên đăng nhập đã bị thu hồi. Vui lòng đăng nhập lại.")
    return user


def get_optional_current_staff(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> StaffUser | None:
    if credentials is None:
        return None
    return get_current_staff(credentials, db)


ALL_STAFF_PERMISSIONS = (
    "can_share_bm",
    "can_revoke_bm",
    "can_sync_sheets",
    "can_auto_set_camp",
    "can_view_finance",
    "can_send_telegram",
    "can_manage_materials",
)


def is_admin_staff(user: StaffUser) -> bool:
    return getattr(user, "role", None) in {"OWNER", "ADMIN", "admin"}


def effective_permissions(user: StaffUser) -> list[str]:
    if is_admin_staff(user):
        return list(ALL_STAFF_PERMISSIONS)
    explicit = getattr(user, "permissions", None)
    if explicit is not None:
        return [p for p in explicit if p in ALL_STAFF_PERMISSIONS]
    if getattr(user, "role", None) == "STAFF_OPS":
        return ["can_share_bm", "can_revoke_bm"]
    if getattr(user, "role", None) == "ACCOUNTANT":
        return ["can_view_finance"]
    return []


def has_permission(user: StaffUser, permission: str) -> bool:
    return is_admin_staff(user) or permission in effective_permissions(user)


def resolve_staff_scope(db: Session, user: StaffUser) -> dict[str, Any]:
    """Return {'is_admin': bool, 'customer_ids': list[int] | None, 'team_ids': list[int] | None}."""
    if is_admin_staff(user):
        return {"is_admin": True, "customer_ids": None, "team_ids": None}

    from sqlalchemy import select
    from app.models.customer import Customer
    from app.models.staff import StaffCustomerAssignment, StaffMember
    from app.models.team import StaffTeamAssignment

    linked_members = db.scalars(select(StaffMember).where(StaffMember.user_id == user.id)).all()
    # Once linked, CRM assignments are authoritative; stale JSON must not restore revoked access.
    customer_ids = set() if linked_members else {int(cid) for cid in (user.assigned_customer_ids or [])}
    team_ids = set() if linked_members else {int(tid) for tid in (user.team_ids or [])}
    member_ids = [member.id for member in linked_members if member.status == "ACTIVE"]
    if member_ids:
        customer_ids.update(
            db.scalars(
                select(StaffCustomerAssignment.customer_id).where(
                    StaffCustomerAssignment.staff_id.in_(member_ids),
                    StaffCustomerAssignment.is_active.is_(True),
                )
            ).all()
        )
        team_ids.update(
            db.scalars(
                select(StaffTeamAssignment.team_id).where(
                    StaffTeamAssignment.staff_id.in_(member_ids),
                    StaffTeamAssignment.is_active.is_(True),
                    StaffTeamAssignment.manage_full_team.is_(True),
                )
            ).all()
        )
    if team_ids:
        customer_ids.update(
            db.scalars(select(Customer.id).where(Customer.team_id.in_(team_ids))).all()
        )
    return {
        "is_admin": False,
        "customer_ids": sorted(customer_ids),
        "team_ids": sorted(team_ids),
    }


def _valid_telegram_admin_token(request: Request) -> bool:
    supplied = request.headers.get("x-admin-token") or request.headers.get("x-adsos-admin-token") or ""
    expected = settings.exchange_admin_token
    return (
        request.scope["path"].startswith("/api/v1/telegram/")
        and len(expected) >= 16
        and hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
    )


def authorize_staff_route(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> None:
    """Mặc định từ chối. Ngoại lệ phải khai tường minh trong app.core.access."""
    if route_matches(request, PUBLIC_ROUTES) or route_matches(request, SELF_AUTHENTICATED_ROUTES):
        return
    # Có Bearer thì xét theo nhân sự; header Client Key đi kèm bị bỏ qua.
    if credentials is None and route_matches(request, CLIENT_KEY_ROUTES) and authorized_client_key(request, db):
        return
    if _valid_telegram_admin_token(request):
        return
    if credentials is None:
        if is_local_bypass(request):
            return  # Guard riêng của từng route vẫn chạy tiếp.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bạn chưa đăng nhập.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    staff = get_current_staff(credentials, db)
    if is_admin_staff(staff):
        return
    path = request.scope["path"].removeprefix("/api/v1")
    read_paths = {
        "/auth/me", "/dashboard/overview", "/dashboard/operational",
        "/dashboard/accounts", "/dashboard/customer-finance", "/customers", "/preferences/ui", "/preferences/monthly-rates",
        "/copilot/status",
    }
    if request.method == "GET" and path in read_paths:
        return
    if (request.method, path) in {("POST", "/auth/change-password"), ("PUT", "/preferences/ui"), ("POST", "/copilot/chat")}:
        return
    # Gửi tin cho khách phụ trách; router kiểm tra phạm vi khách. Phần còn lại của /telegram vẫn chỉ admin.
    if (request.method, path) in {
        ("GET", "/telegram/customer-messages/customers"),
        ("GET", "/telegram/customer-messages/history"),
        ("GET", "/telegram/customer-messages/topup-candidates"),
        ("POST", "/telegram/customer-messages/preview"),
        ("POST", "/telegram/customer-messages/send"),
    } and has_permission(staff, "can_send_telegram"):
        return
    # Hộp thư Live Chat (D-102): router + service kiểm phạm vi Team/Customer của từng chat_id.
    if (path == "/inbox" or path.startswith("/inbox/")) and has_permission(staff, "can_send_telegram"):
        return
    # Kho nguyên liệu (D-113): chỉ quyền can_manage_materials; chỉ bán hàng/khách lẻ/VIA-TKQC (VIA luôn che bí mật).
    # Báo cáo, giá nhập, vốn quỹ, import, reveal, xoá, link-customer KHÔNG nằm trong danh sách này (admin-only).
    if has_permission(staff, "can_manage_materials") and (
        (request.method in {"GET", "POST", "PATCH"} and re.fullmatch(r"/materials/(sales|assignments|buyers)(/\d+)?", path))
        or (request.method == "GET" and path == "/materials/vias")
        or (request.method == "POST" and path in {"/materials/vias/sell", "/materials/vias/check-live", "/materials/vias/export"})
    ):
        return
    if path == "/ad-accounts/share-bm" or path.startswith("/ad-accounts/share-bm/"):
        if has_permission(staff, "can_share_bm") or has_permission(staff, "can_revoke_bm"):
            return
    raise HTTPException(403, "Chức năng nằm ngoài quyền và phạm vi được phân công.")


def require_owner(current_staff: StaffUser = Depends(get_current_staff)) -> StaffUser:
    if not is_admin_staff(current_staff):
        raise HTTPException(status_code=403, detail="Chỉ OWNER hoặc ADMIN được phép thực hiện thao tác này.")
    return current_staff


def require_permission(permission: str):
    def _dep(current_staff: StaffUser = Depends(get_current_staff)) -> StaffUser:
        if not has_permission(current_staff, permission):
            raise HTTPException(status_code=403, detail=f"Tài khoản không có quyền {permission}.")
        return current_staff
    return _dep


def mask_sensitive_data(user: StaffUser) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "name": user.full_name or user.username,
        "full_name": user.full_name,
        "email": user.email,
        "role": user.role,
        "role_type": "admin" if is_admin_staff(user) else "staff",
        "company_id": getattr(user, "company_id", None),
        "team_ids": getattr(user, "team_ids", None) or [],
        "assigned_customer_ids": user.assigned_customer_ids or [],
        "permissions": effective_permissions(user),
        "token_version": int(getattr(user, "token_version", 1) or 1),
        "is_active": user.is_active,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def log_staff_action(
    db_session: Session,
    staff: StaffUser,
    action_type: str,
    *,
    target_bm_id: str | None = None,
    target_account_ids: list[str] | None = None,
    recipient_info: str | None = None,
    status_value: str = "SUCCESS",
    detail: str | None = None,
) -> StaffAuditLog:
    entry = StaffAuditLog(
        staff_id=staff.id,
        username=staff.username,
        role=staff.role,
        action_type=action_type,
        target_bm_id=target_bm_id,
        target_account_ids=target_account_ids,
        recipient_info=recipient_info,
        status=status_value,
        detail=detail,
    )
    db_session.add(entry)
    return entry


def seed_default_owner() -> None:
    if not settings.staff_seed_default_owner or settings.app_env != "local":
        return
    from sqlalchemy.exc import OperationalError
    from app.db import SessionLocal

    with SessionLocal() as db:
        try:
            if db.query(StaffUser).filter(StaffUser.username == "admin").first() is None:
                db.add(
                    StaffUser(
                        username="admin",
                        full_name="Quản trị hệ thống",
                        email="admin@adsos.local",
                        password_hash=hash_password("Admin@123"),
                        role="OWNER",
                        is_active=True,
                    )
                )
                db.commit()
        except OperationalError:
            db.rollback()
