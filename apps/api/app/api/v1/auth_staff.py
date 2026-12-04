from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import (
    ALL_STAFF_PERMISSIONS,
    create_access_token,
    get_current_staff,
    log_staff_action,
    mask_sensitive_data,
    require_owner,
)
from app.db import get_db
from app.models.customer import Customer
from app.models.staff import KNOWN_DEFAULT_ADMIN_PASSWORD, StaffAuditLog, StaffMember, StaffUser, hash_password, verify_password
from app.models.team import Team
from app.services import staff_crm

StaffRole = Literal["OWNER", "ADMIN", "STAFF_OPS", "STAFF_SUPPORT", "ACCOUNTANT", "admin", "staff"]


def _normalize_role(role: str) -> str:
    if role == "admin":
        return "ADMIN"
    if role == "staff":
        return "STAFF_OPS"
    return role


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class StaffCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=120, pattern=r"^[A-Za-z0-9_.-]+$")
    full_name: str = Field(min_length=1, max_length=200)
    email: str = Field(default="", max_length=200)
    password: str = Field(min_length=8, max_length=200)
    role: StaffRole = "STAFF_OPS"
    company_id: int | None = None
    team_ids: list[int] = Field(default_factory=list)
    assigned_customer_ids: list[int] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    crm_staff_id: int | None = Field(default=None, gt=0)
    create_crm_profile: bool = False


class StaffUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=200)
    password: str | None = Field(default=None, min_length=8, max_length=200)
    role: StaffRole | None = None
    company_id: int | None = None
    team_ids: list[int] | None = None
    assigned_customer_ids: list[int] | None = None
    permissions: list[str] | None = None
    is_active: bool | None = None
    crm_staff_id: int | None = Field(default=None, gt=0)


class StaffResetPasswordRequest(BaseModel):
    new_password: str | None = Field(default=None, min_length=8, max_length=200)


def _validate_customer_ids(db: Session, customer_ids: list[int]) -> list[int]:
    cleaned = sorted(set(customer_ids))
    if not cleaned:
        return []
    existing = set(db.scalars(select(Customer.id).where(Customer.id.in_(cleaned))).all())
    missing = [customer_id for customer_id in cleaned if customer_id not in existing]
    if missing:
        raise HTTPException(status_code=422, detail=f"Không tìm thấy khách hàng: {', '.join(map(str, missing))}.")
    return cleaned


def _validate_team_ids(db: Session, team_ids: list[int]) -> list[int]:
    cleaned = sorted(set(team_ids))
    if not cleaned:
        return []
    existing = set(db.scalars(select(Team.id).where(Team.id.in_(cleaned))).all())
    missing = [team_id for team_id in cleaned if team_id not in existing]
    if missing:
        raise HTTPException(status_code=422, detail=f"Không tìm thấy Team: {', '.join(map(str, missing))}.")
    return cleaned


def _validate_permissions(permissions: list[str]) -> list[str]:
    cleaned = sorted(set(p.strip() for p in permissions if p.strip()))
    invalid = [p for p in cleaned if p not in ALL_STAFF_PERMISSIONS]
    if invalid:
        raise HTTPException(status_code=422, detail=f"Quyền không hợp lệ: {', '.join(invalid)}.")
    return cleaned


def _sync_account_crm(db: Session, user: StaffUser, payload: StaffCreateRequest | StaffUpdateRequest) -> int | None:
    """crm_staff_id: không gửi = giữ nguyên; null (PATCH) = gỡ liên kết; ID khác = chuyển hồ sơ."""
    fields = payload.model_fields_set
    existing = db.scalars(select(StaffMember).where(StaffMember.user_id == user.id)).all()
    target = None
    if payload.crm_staff_id is not None:
        target = db.get(StaffMember, payload.crm_staff_id)
        if target is None:
            raise HTTPException(404, "Không tìm thấy nhân viên CRM.")
    unlink = isinstance(payload, StaffUpdateRequest) and "crm_staff_id" in fields and target is None
    if len(existing) > 1 and target is None and not unlink:
        raise ValueError("Tài khoản đã liên kết nhiều hồ sơ CRM; cần gỡ liên kết trùng trước khi sửa quyền.")

    new_link = target is not None and target.user_id != user.id
    was_linked = bool(existing)
    if unlink or target is not None:
        staff_crm.lock_login_account(db, user.id)
        for old in existing:
            if target is None or old.id != target.id:
                old.user_id = None
        db.flush()
    if unlink:
        # Phạm vi cũ thuộc về hồ sơ CRM vừa gỡ; chỉ giữ những gì request gửi tường minh.
        if "assigned_customer_ids" not in fields:
            user.assigned_customer_ids = []
        if "team_ids" not in fields:
            user.team_ids = []
        if was_linked:
            staff_crm.sync_staff_telegram_scope(db)
        return None

    member = target or (existing[0] if existing else None)
    if target is not None:
        staff_crm.bind_login_account(db, target, user)
        # Liên kết lần đầu: không xóa trắng phạm vi login. Chuyển hồ sơ: theo hồ sơ mới.
        if new_link and not was_linked and not fields & {"assigned_customer_ids", "team_ids"}:
            staff_crm.adopt_login_access(db, target, user)
    elif member is None and isinstance(payload, StaffCreateRequest) and payload.create_crm_profile:
        member = StaffMember(name=user.full_name, status="ACTIVE")
        db.add(member); db.flush()
        staff_crm.bind_login_account(db, member, user)
    if member is None:
        return None
    profile = next(p for p in staff_crm.staff_access_profiles(db) if p["id"] == member.id)
    customer_ids = (user.assigned_customer_ids or []) if "assigned_customer_ids" in payload.model_fields_set else profile["assigned_customer_ids"]
    team_ids = (user.team_ids or []) if "team_ids" in payload.model_fields_set else profile["team_ids"]
    staff_crm.sync_crm_access_from_login(db, user,
        customer_ids=_validate_customer_ids(db, customer_ids), team_ids=_validate_team_ids(db, team_ids),
        full_name=member.name if new_link else payload.full_name)
    staff_crm.sync_staff_telegram_scope(db)
    return member.id


auth_router = APIRouter(prefix="/auth", tags=["Xác thực nhân sự"])
staff_router = APIRouter(prefix="/staff", tags=["Quản lý nhân sự"])
router = auth_router


@auth_router.post("/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> dict:
    user = db.scalar(select(StaffUser).where(StaffUser.username == payload.username.strip()))
    if user is None or not user.is_active or not verify_password(user.password_hash, payload.password):
        raise HTTPException(status_code=401, detail="Tên đăng nhập hoặc mật khẩu không đúng.")
    user.last_login_at = datetime.now(timezone.utc)
    log_staff_action(db, user, "LOGIN", detail="Đăng nhập thành công.")
    db.commit()
    return {
        "access_token": create_access_token(user.id, token_version=int(getattr(user, "token_version", 1) or 1)),
        "token_type": "bearer",
        "user": mask_sensitive_data(user),
    }


@auth_router.get("/me")
def me(current_staff: StaffUser = Depends(get_current_staff)) -> dict:
    return mask_sensitive_data(current_staff)


@auth_router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    if not verify_password(current_staff.password_hash, payload.old_password):
        raise HTTPException(status_code=400, detail="Mật khẩu hiện tại không đúng.")
    if payload.new_password == payload.old_password:
        raise HTTPException(status_code=400, detail="Mật khẩu mới phải khác mật khẩu hiện tại.")
    if payload.new_password == KNOWN_DEFAULT_ADMIN_PASSWORD:
        raise HTTPException(status_code=400, detail="Không được dùng lại mật khẩu mặc định của hệ thống.")
    current_staff.password_hash = hash_password(payload.new_password)
    current_staff.token_version = int(getattr(current_staff, "token_version", 1) or 1) + 1
    log_staff_action(db, current_staff, "UPDATE_ACCOUNT", detail="Đã đổi mật khẩu cá nhân.")
    db.commit()
    return {"message": "Đổi mật khẩu thành công."}


@staff_router.get("")
def list_staff(
    _: StaffUser = Depends(require_owner),
    db: Session = Depends(get_db),
) -> list[dict]:
    linked = {p["user_id"]: p for p in staff_crm.staff_access_profiles(db) if p["user_id"] is not None}
    rows = []
    for user in db.scalars(select(StaffUser).order_by(StaffUser.id)):
        profile = linked.get(user.id)
        row = {**mask_sensitive_data(user), "crm_staff_id": profile["id"] if profile else None}
        if profile:
            row.update(full_name=profile["name"], name=profile["name"],
                       assigned_customer_ids=profile["assigned_customer_ids"] if profile["status"] == "ACTIVE" else [],
                       team_ids=profile["team_ids"] if profile["status"] == "ACTIVE" else [])
        rows.append(row)
    return rows


@staff_router.post("", status_code=status.HTTP_201_CREATED)
def create_staff(
    payload: StaffCreateRequest,
    current_staff: StaffUser = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    username = payload.username.strip()
    if db.scalar(select(StaffUser).where(StaffUser.username == username)) is not None:
        raise HTTPException(status_code=409, detail="Tên đăng nhập đã tồn tại.")
    assigned_ids = _validate_customer_ids(db, payload.assigned_customer_ids)
    team_ids = _validate_team_ids(db, payload.team_ids)
    permissions = _validate_permissions(payload.permissions)
    normalized_role = _normalize_role(payload.role)
    user = StaffUser(
        username=username,
        full_name=payload.full_name.strip(),
        email=payload.email.strip() or None,
        password_hash=hash_password(payload.password),
        role=normalized_role,
        company_id=payload.company_id,
        team_ids=team_ids,
        assigned_customer_ids=assigned_ids,
        permissions=permissions,
        token_version=1,
        is_active=True,
    )
    db.add(user)
    db.flush()
    try:
        crm_staff_id = _sync_account_crm(db, user, payload)
    except (ValueError, HTTPException) as exc:
        db.rollback()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(409, str(exc)) from exc
    log_staff_action(db, current_staff, "STAFF_CRUD", detail=f"Đã tạo nhân sự {username} với vai trò {normalized_role}.")
    db.commit()
    db.refresh(user)
    return {**mask_sensitive_data(user), "crm_staff_id": crm_staff_id, "message": "Tạo nhân viên thành công."}


@staff_router.patch("/{staff_id}")
def update_staff(
    staff_id: int,
    payload: StaffUpdateRequest,
    current_staff: StaffUser = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(StaffUser, staff_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên.")
    if payload.is_active is False and user.role == "OWNER" and user.is_active:
        owner_count = db.query(StaffUser).filter(StaffUser.role == "OWNER", StaffUser.is_active.is_(True)).count()
        if owner_count <= 1:
            raise HTTPException(status_code=409, detail="Không thể vô hiệu hóa OWNER cuối cùng.")
    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()
    if payload.email is not None:
        user.email = payload.email.strip() or None
    if payload.role is not None:
        normalized_role = _normalize_role(payload.role)
        if user.role == "OWNER" and normalized_role != "OWNER":
            owner_count = db.query(StaffUser).filter(StaffUser.role == "OWNER", StaffUser.is_active.is_(True)).count()
            if owner_count <= 1:
                raise HTTPException(status_code=409, detail="Không thể hạ quyền OWNER đang hoạt động cuối cùng.")
        user.role = normalized_role
    if payload.company_id is not None:
        user.company_id = payload.company_id
    if payload.team_ids is not None:
        user.team_ids = _validate_team_ids(db, payload.team_ids)
    if payload.assigned_customer_ids is not None:
        user.assigned_customer_ids = _validate_customer_ids(db, payload.assigned_customer_ids)
    if payload.permissions is not None:
        user.permissions = _validate_permissions(payload.permissions)
    if payload.is_active is not None:
        if user.id == current_staff.id and not payload.is_active:
            raise HTTPException(status_code=409, detail="Bạn không thể tự khóa tài khoản đang đăng nhập.")
        if user.is_active and not payload.is_active:
            user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
        user.is_active = payload.is_active
    if payload.password:
        user.password_hash = hash_password(payload.password)
        user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
    try:
        crm_staff_id = _sync_account_crm(db, user, payload)
    except (ValueError, HTTPException) as exc:
        db.rollback()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(409, str(exc)) from exc
    log_staff_action(db, current_staff, "STAFF_CRUD", detail=f"Đã cập nhật nhân sự {user.username}.")
    db.commit()
    db.refresh(user)
    return {**mask_sensitive_data(user), "crm_staff_id": crm_staff_id, "message": "Cập nhật nhân viên thành công."}


@staff_router.post("/{staff_id}/reset-password")
def reset_staff_password_or_sessions(
    staff_id: int,
    payload: StaffResetPasswordRequest,
    current_staff: StaffUser = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(StaffUser, staff_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên.")
    if payload.new_password:
        if payload.new_password == KNOWN_DEFAULT_ADMIN_PASSWORD:
            raise HTTPException(status_code=400, detail="Không được dùng mật khẩu mặc định của hệ thống.")
        user.password_hash = hash_password(payload.new_password)
    user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
    detail = f"Đã reset mật khẩu và thu hồi phiên đăng nhập của {user.username}." if payload.new_password else f"Đã đăng xuất mọi thiết bị của {user.username}."
    log_staff_action(db, current_staff, "STAFF_CRUD", detail=detail)
    db.commit()
    db.refresh(user)
    return {**mask_sensitive_data(user), "message": detail}


@staff_router.delete("/{staff_id}")
def delete_staff(
    staff_id: int,
    current_staff: StaffUser = Depends(require_owner),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    user = db.get(StaffUser, staff_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nhân viên.")
    if user.id == current_staff.id:
        raise HTTPException(status_code=409, detail="Bạn không thể tự vô hiệu hóa tài khoản đang đăng nhập.")
    if user.role == "OWNER":
        owner_count = db.query(StaffUser).filter(StaffUser.role == "OWNER", StaffUser.is_active.is_(True)).count()
        if owner_count <= 1:
            raise HTTPException(status_code=409, detail="Không thể vô hiệu hóa OWNER cuối cùng.")
    user.is_active = False
    user.token_version = int(getattr(user, "token_version", 1) or 1) + 1
    log_staff_action(db, current_staff, "STAFF_CRUD", detail=f"Đã vô hiệu hóa nhân sự {user.username}.")
    db.commit()
    return {"message": "Đã vô hiệu hóa nhân viên và giữ nguyên lịch sử thao tác."}


@staff_router.get("/audit-logs")
def list_audit_logs(
    staff_id: int | None = None,
    username: str | None = None,
    role: str | None = None,
    action_type: str | None = None,
    log_status: str | None = None,
    _: StaffUser = Depends(require_owner),
    db: Session = Depends(get_db),
) -> list[dict]:
    query = select(StaffAuditLog)
    if staff_id is not None:
        query = query.where(StaffAuditLog.staff_id == staff_id)
    if username:
        query = query.where(StaffAuditLog.username == username)
    if role:
        query = query.where(StaffAuditLog.role == role)
    if action_type:
        query = query.where(StaffAuditLog.action_type == action_type)
    if log_status:
        query = query.where(StaffAuditLog.status == log_status)
    logs = db.scalars(query.order_by(StaffAuditLog.created_at.desc()).limit(500)).all()
    return [
        {
            "id": log.id,
            "staff_id": log.staff_id,
            "username": log.username,
            "role": log.role,
            "action_type": log.action_type,
            "target_bm_id": log.target_bm_id,
            "target_account_ids": log.target_account_ids,
            "recipient_info": log.recipient_info,
            "status": log.status,
            "detail": log.detail,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        }
        for log in logs
    ]
