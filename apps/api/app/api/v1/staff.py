"""API CRM Quản lý Nhân viên (/api/v1/staff-crm): hồ sơ, gán khách hàng, tính lương & hoa hồng."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.local_admin import require_local_admin_or_owner
from app.db import get_db
from app.models.customer import Customer
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser
from app.models.team import StaffTeamAssignment, Team
from app.services import staff_crm as service
from app.services.telegram_bot import get_configured_telegram_connector
from app.services.telegram_menu import refresh_staff_menus

router = APIRouter(
    prefix="/staff-crm",
    tags=["staff-crm"],
    dependencies=[Depends(require_local_admin_or_owner)],
)


class StaffCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    phone: Optional[str] = Field(None, max_length=64)
    telegram_chat_id: Optional[str] = Field(None, max_length=64)
    telegram_username: Optional[str] = Field(None, max_length=64)
    role_title: str = Field("CSKH", min_length=1, max_length=64)
    joined_at: Optional[date] = None
    base_salary: Decimal = Field(Decimal("0.00"), ge=0, max_digits=18, decimal_places=2)
    status: Literal["ACTIVE", "INACTIVE"] = "ACTIVE"
    note: Optional[str] = None
    user_id: Optional[int] = None


class StaffUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    phone: Optional[str] = Field(None, max_length=64)
    telegram_chat_id: Optional[str] = Field(None, max_length=64)
    telegram_username: Optional[str] = Field(None, max_length=64)
    role_title: Optional[str] = Field(None, min_length=1, max_length=64)
    joined_at: Optional[date] = None
    base_salary: Optional[Decimal] = Field(None, ge=0, max_digits=18, decimal_places=2)
    status: Optional[Literal["ACTIVE", "INACTIVE"]] = None
    note: Optional[str] = None
    user_id: Optional[int] = None


class StaffCustomerItem(BaseModel):
    customer_id: int
    acquisition_type: Literal["STAFF_BROUGHT", "COMPANY_ASSIGNED"] = "COMPANY_ASSIGNED"
    commission_basis: Literal["ON_SERVICE_FEE", "ON_SPEND"] = "ON_SERVICE_FEE"
    commission_rate: Decimal = Field(Decimal("0.0000"), ge=0, le=1, max_digits=6, decimal_places=4)
    effective_from: Optional[date] = None
    note: Optional[str] = None


class StaffCustomerAssignRequest(BaseModel):
    assignments: list[StaffCustomerItem] = Field(default_factory=list, max_length=500)


class StaffTeamItem(BaseModel):
    team_id: int
    manage_full_team: bool = False
    commission_basis: Literal["ON_SERVICE_FEE", "ON_SPEND"] = "ON_SERVICE_FEE"
    commission_rate: Decimal = Field(Decimal("0.0000"), ge=0, le=1, max_digits=6, decimal_places=4)


class StaffTeamAssignRequest(BaseModel):
    team_assignments: list[StaffTeamItem] = Field(default_factory=list, max_length=100)


@router.get("")
def list_staff(
    month: Optional[str] = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return service.list_staff_overview(db, month=month)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/access-profiles")
def access_profiles(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return service.staff_access_profiles(db)


def _link_user(db: Session, member: StaffMember, user_id: int) -> None:
    user = db.get(StaffUser, user_id)
    if user is None:
        db.rollback()
        raise HTTPException(404, "Không tìm thấy tài khoản đăng nhập.")
    newly_linked = member.user_id != user_id
    try:
        service.bind_login_account(db, member, user)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    if newly_linked:
        try:
            service.adopt_login_access(db, member, user)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(422, str(exc)) from exc


def _refresh_menus(db: Session, chat_ids: set[str]) -> None:
    refresh_staff_menus(db, get_configured_telegram_connector(db), chat_ids)


def _member_for_edit(db: Session, staff_id: int) -> StaffMember:
    member = db.get(StaffMember, staff_id)
    if member is None:
        raise HTTPException(404, "Không tìm thấy nhân viên")
    # Use the same account-before-assignment lock order as the permission editor.
    if member.user_id is not None:
        service.lock_login_account(db, member.user_id)
    return member


@router.post("", status_code=201)
def create_staff(payload: StaffCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    member = StaffMember(
        name=payload.name.strip(),
        phone=(payload.phone or "").strip() or None,
        telegram_chat_id=(payload.telegram_chat_id or "").strip() or None,
        telegram_username=(payload.telegram_username or "").strip().lstrip("@") or None,
        role_title=payload.role_title.strip(),
        joined_at=payload.joined_at,
        base_salary=payload.base_salary,
        status=payload.status,
        note=(payload.note or "").strip() or None,
    )
    db.add(member)
    db.flush()
    if payload.user_id is not None:
        _link_user(db, member, payload.user_id)
        db.flush()
    service.sync_staff_telegram_scope(db)
    db.commit()
    db.refresh(member)
    _refresh_menus(db, {member.telegram_chat_id or ""})
    return {"id": member.id, "name": member.name, "status": member.status}


@router.get("/{staff_id}")
def get_staff(
    staff_id: int,
    month: Optional[str] = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return service.get_staff_detail(db, staff_id, month=month)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.patch("/{staff_id}")
def update_staff(staff_id: int, payload: StaffUpdate, db: Session = Depends(get_db)) -> dict[str, Any]:
    member = _member_for_edit(db, staff_id)
    before = (member.telegram_chat_id or "", member.status)

    if "user_id" in payload.model_fields_set:
        if payload.user_id is None:
            previous_user = db.get(StaffUser, member.user_id) if member.user_id else None
            member.user_id = None
            if previous_user:
                previous_user.assigned_customer_ids = []
                previous_user.team_ids = []
        else:
            _link_user(db, member, payload.user_id)

    if payload.name is not None:
        member.name = payload.name.strip()
    if payload.phone is not None:
        member.phone = payload.phone.strip() or None
    if payload.telegram_chat_id is not None:
        member.telegram_chat_id = payload.telegram_chat_id.strip() or None
    if payload.telegram_username is not None:
        member.telegram_username = payload.telegram_username.strip().lstrip("@") or None
    if payload.role_title is not None:
        member.role_title = payload.role_title.strip()
    if payload.joined_at is not None:
        member.joined_at = payload.joined_at
    if payload.base_salary is not None:
        member.base_salary = payload.base_salary
    if payload.status is not None:
        member.status = payload.status
    if payload.note is not None:
        member.note = payload.note.strip() or None
    db.flush()
    service.sync_staff_telegram_scope(db)
    db.commit()
    if before != (member.telegram_chat_id or "", member.status):
        _refresh_menus(db, {before[0], member.telegram_chat_id or ""})
    return {"id": member.id, "name": member.name, "status": member.status}


@router.put("/{staff_id}/customers")
def set_staff_customers(
    staff_id: int,
    payload: StaffCustomerAssignRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    member = _member_for_edit(db, staff_id)

    existing = {
        a.customer_id: a
        for a in db.scalars(
            select(StaffCustomerAssignment).where(StaffCustomerAssignment.staff_id == staff_id)
        ).all()
    }
    incoming_ids = [item.customer_id for item in payload.assignments]
    if incoming_ids:
        valid_cids = set(
            db.scalars(select(Customer.id).where(Customer.id.in_(incoming_ids))).all()
        )
        missing = [cid for cid in incoming_ids if cid not in valid_cids]
        if missing:
            raise HTTPException(404, f"Không tìm thấy khách hàng: {missing}")

    incoming_set = set(incoming_ids)
    for cid, asg in existing.items():
        if cid not in incoming_set:
            asg.is_active = False

    for item in payload.assignments:
        asg = existing.get(item.customer_id)
        if asg is None:
            asg = StaffCustomerAssignment(
                staff_id=staff_id,
                customer_id=item.customer_id,
            )
            db.add(asg)
        asg.acquisition_type = item.acquisition_type
        asg.commission_basis = item.commission_basis
        asg.commission_rate = item.commission_rate
        asg.effective_from = item.effective_from
        asg.note = (item.note or "").strip() or None
        asg.is_active = True

    db.flush()
    service.sync_staff_telegram_scope(db)
    db.commit()
    return {"staff_id": staff_id, "assigned_count": len(incoming_set)}


@router.delete("/{staff_id}/customers/{customer_id}")
def unassign_staff_customer(
    staff_id: int,
    customer_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _member_for_edit(db, staff_id)
    asg = db.scalar(
        select(StaffCustomerAssignment).where(
            StaffCustomerAssignment.staff_id == staff_id,
            StaffCustomerAssignment.customer_id == customer_id,
            StaffCustomerAssignment.is_active.is_(True),
        )
    )
    if asg is None:
        raise HTTPException(404, "Không tìm thấy phân công khách hàng")
    asg.is_active = False
    db.flush()
    service.sync_staff_telegram_scope(db)
    db.commit()
    return {"status": "UNASSIGNED", "staff_id": staff_id, "customer_id": customer_id}


@router.put("/{staff_id}/teams")
def set_staff_teams(
    staff_id: int,
    payload: StaffTeamAssignRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    member = _member_for_edit(db, staff_id)

    incoming_ids = [item.team_id for item in payload.team_assignments]
    if incoming_ids:
        valid_tids = set(db.scalars(select(Team.id).where(Team.id.in_(incoming_ids))).all())
        missing = [tid for tid in incoming_ids if tid not in valid_tids]
        if missing:
            raise HTTPException(404, f"Không tìm thấy Team: {missing}")

    existing = {
        ta.team_id: ta
        for ta in db.scalars(
            select(StaffTeamAssignment).where(StaffTeamAssignment.staff_id == staff_id)
        ).all()
    }
    incoming_set = set(incoming_ids)
    for tid, ta in existing.items():
        if tid not in incoming_set:
            ta.is_active = False

    for item in payload.team_assignments:
        ta = existing.get(item.team_id)
        if ta is None:
            ta = StaffTeamAssignment(staff_id=staff_id, team_id=item.team_id)
            db.add(ta)
        ta.manage_full_team = bool(item.manage_full_team)
        ta.commission_basis = item.commission_basis
        ta.commission_rate = item.commission_rate
        ta.is_active = True

    db.flush()
    service.sync_staff_telegram_scope(db)
    db.commit()
    return {"staff_id": staff_id, "team_count": len(incoming_set)}
