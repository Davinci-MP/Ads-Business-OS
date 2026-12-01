"""API quản lý & xác thực Key cá nhân cho Extension ADS (Thin Bridge + /adscheck?ext=1)."""

from __future__ import annotations

import os
import secrets
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.local_admin import require_local_admin_or_owner
from app.db import get_db
from app.models.customer import Customer, utcnow
from app.models.extension_auth import ExtensionAccessKey
from app.models.staff import StaffMember


def generate_extension_key_value() -> str:
    return f"adsos_ext_{secrets.token_urlsafe(24)}"


def resolve_extension_access_key(db: Session, raw_key: str | None) -> dict[str, Any]:
    """Xác thực X-Extension-Key (hỗ trợ cả adsos_br_... cũ để tương thích ngược)."""
    from app.services.app_settings import verify_bridge_sync_token

    candidate = str(raw_key or "").strip()
    if not candidate:
        raise HTTPException(401, "Thiếu X-Extension-Key.")

    if verify_bridge_sync_token(db, candidate):
        return {
            "valid": True,
            "role": "ADMIN",
            "owner_name": "Bridge Admin",
            "customer_id": None,
            "staff_id": None,
            "key_obj": None,
            "is_legacy_bridge": True,
        }

    key_obj = db.scalar(select(ExtensionAccessKey).where(ExtensionAccessKey.key_value == candidate))
    if key_obj is None:
        raise HTTPException(401, "Key Extension không hợp lệ.")
    if not key_obj.is_active:
        raise HTTPException(403, "Key Extension đã bị thu hồi hoặc tạm khóa.")

    owner_name = key_obj.label
    if key_obj.customer_id is not None:
        customer = db.get(Customer, key_obj.customer_id)
        if customer is None or not customer.is_active:
            raise HTTPException(403, "Tài khoản khách hàng gắn với Key đã ngừng hoạt động.")
        owner_name = customer.name

    if key_obj.staff_id is not None:
        staff = db.get(StaffMember, key_obj.staff_id)
        if staff is None or staff.status != "ACTIVE":
            raise HTTPException(403, "Nhân viên gắn với Key đã ngừng hoạt động.")
        owner_name = staff.name

    return {
        "valid": True,
        "role": key_obj.role,
        "owner_name": owner_name,
        "customer_id": key_obj.customer_id,
        "staff_id": key_obj.staff_id,
        "key_obj": key_obj,
        "is_legacy_bridge": False,
    }


def _serialize_key(k: ExtensionAccessKey) -> dict[str, Any]:
    return {
        "id": k.id,
        "label": k.label,
        "key_value": k.key_value,
        "role": k.role,
        "customer_id": k.customer_id,
        "staff_id": k.staff_id,
        "is_active": k.is_active,
        "use_count": k.use_count,
        "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
        "created_at": k.created_at.isoformat() if k.created_at else None,
    }


class VerifyKeyRequest(BaseModel):
    key: Optional[str] = None


class CreateOrGetKeyRequest(BaseModel):
    label: Optional[str] = Field(None, max_length=255)
    role: str = Field("CUSTOMER", description="CUSTOMER | STAFF | ADMIN")
    customer_id: Optional[int] = None
    staff_id: Optional[int] = None
    reuse_existing: bool = True


ext_public_router = APIRouter(prefix="/ext", tags=["extension-auth"])
ext_admin_router = APIRouter(
    prefix="/ext",
    tags=["extension-auth-admin"],
    dependencies=[Depends(require_local_admin_or_owner)],
)


@ext_public_router.post("/verify-key")
def verify_extension_key_endpoint(
    request: Request,
    body: Optional[VerifyKeyRequest] = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Xác thực 1 Key cá nhân dùng trên nhiều Chrome Profile."""
    raw_key = (
        request.headers.get("x-extension-key")
        or request.headers.get("x-bridge-token")
        or (body.key if body else None)
    )
    ctx = resolve_extension_access_key(db, raw_key)
    key_obj: Optional[ExtensionAccessKey] = ctx.get("key_obj")
    if key_obj is not None:
        key_obj.use_count = int(key_obj.use_count or 0) + 1
        key_obj.last_used_at = utcnow()
        db.commit()

    return {
        "valid": True,
        "role": ctx["role"],
        "owner_name": ctx["owner_name"],
        "customer_id": ctx["customer_id"],
        "staff_id": ctx["staff_id"],
        "can_sync_crm": True,
        "can_api_fallback": True,
        "can_spend_cap": True,
        "can_export_csv": True,
    }


@ext_public_router.get("/version")
def get_extension_version_endpoint(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Trả về phiên bản vỏ Extension (.zip) mới nhất & web_build_id."""
    from app.services.app_settings import get_extension_distribution_config

    cfg = get_extension_distribution_config(db)
    web_build_id = (
        os.environ.get("RAILWAY_GIT_COMMIT_SHA")
        or os.environ.get("VERCEL_GIT_COMMIT_SHA")
        or "2026.12.01"
    )[:12]
    return {
        "latest_bridge_version": cfg["latest_bridge_version"],
        "web_build_id": web_build_id,
    }


@ext_admin_router.get("/keys")
def list_extension_keys_endpoint(
    customer_id: Optional[int] = Query(None),
    staff_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    q = select(ExtensionAccessKey).order_by(ExtensionAccessKey.id.desc())
    if customer_id is not None:
        q = q.where(ExtensionAccessKey.customer_id == customer_id)
    if staff_id is not None:
        q = q.where(ExtensionAccessKey.staff_id == staff_id)
    rows = db.scalars(q).all()
    return {"items": [_serialize_key(r) for r in rows]}


@ext_admin_router.post("/keys")
def create_or_get_extension_key_endpoint(
    body: CreateOrGetKeyRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Tạo nhanh (hoặc trả về key hiện có) cho Khách hàng hoặc Nhân viên."""
    role = body.role.strip().upper()
    if role not in {"CUSTOMER", "STAFF", "ADMIN"}:
        raise HTTPException(400, "role phải là CUSTOMER, STAFF hoặc ADMIN.")

    label = (body.label or "").strip()
    if body.customer_id is not None:
        customer = db.get(Customer, body.customer_id)
        if customer is None:
            raise HTTPException(404, "Không tìm thấy khách hàng.")
        role = "CUSTOMER"
        if not label:
            label = f"Key - {customer.name}"
        if body.reuse_existing:
            existing = db.scalar(
                select(ExtensionAccessKey)
                .where(ExtensionAccessKey.customer_id == body.customer_id)
                .order_by(ExtensionAccessKey.id.desc())
            )
            if existing is not None:
                return {"item": _serialize_key(existing), "created": False}

    if body.staff_id is not None:
        staff = db.get(StaffMember, body.staff_id)
        if staff is None:
            raise HTTPException(404, "Không tìm thấy nhân viên.")
        role = "STAFF"
        if not label:
            label = f"Key - {staff.name}"
        if body.reuse_existing:
            existing = db.scalar(
                select(ExtensionAccessKey)
                .where(ExtensionAccessKey.staff_id == body.staff_id)
                .order_by(ExtensionAccessKey.id.desc())
            )
            if existing is not None:
                return {"item": _serialize_key(existing), "created": False}

    if not label:
        label = f"Key - {role}"

    new_key = ExtensionAccessKey(
        label=label,
        key_value=generate_extension_key_value(),
        role=role,
        customer_id=body.customer_id,
        staff_id=body.staff_id,
        is_active=True,
    )
    db.add(new_key)
    db.commit()
    db.refresh(new_key)
    return {"item": _serialize_key(new_key), "created": True}


@ext_admin_router.patch("/keys/{key_id}/toggle")
def toggle_extension_key_endpoint(
    key_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    key_obj = db.get(ExtensionAccessKey, key_id)
    if key_obj is None:
        raise HTTPException(404, "Không tìm thấy Key Extension.")
    key_obj.is_active = not bool(key_obj.is_active)
    db.commit()
    db.refresh(key_obj)
    return {"item": _serialize_key(key_obj)}


@ext_admin_router.post("/keys/{key_id}/rotate")
def rotate_extension_key_endpoint(
    key_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    key_obj = db.get(ExtensionAccessKey, key_id)
    if key_obj is None:
        raise HTTPException(404, "Không tìm thấy Key Extension.")
    key_obj.key_value = generate_extension_key_value()
    key_obj.is_active = True
    db.commit()
    db.refresh(key_obj)
    return {"item": _serialize_key(key_obj)}
