"""API Đa Công ty / Đa Team & Đồng bộ Link Sheet Team."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import SheetsAPIError, SheetsAuthError
from app.core.local_admin import require_local_admin_or_owner
from app.db import get_db
from app.models.customer import Customer
from app.models.team import Team
from app.services import staff_crm
from app.services import teams as team_service

router = APIRouter(
    prefix="/teams",
    tags=["teams"],
    dependencies=[Depends(require_local_admin_or_owner)],
)


class TeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    company_name: Optional[str] = Field(None, max_length=200)
    sheet_url: Optional[str] = Field(None, max_length=1024)
    group_chat_id: Optional[str] = Field(None, max_length=64)
    partner_leader_ids: Optional[Any] = None
    note: Optional[str] = None
    is_active: bool = True


class TeamUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    company_name: Optional[str] = Field(None, max_length=200)
    sheet_url: Optional[str] = Field(None, max_length=1024)
    group_chat_id: Optional[str] = Field(None, max_length=64)
    partner_leader_ids: Optional[Any] = None
    note: Optional[str] = None
    is_active: Optional[bool] = None


class TeamCustomersAssign(BaseModel):
    customer_ids: list[int] = Field(default_factory=list, max_length=500)


class CustomerSheetLinkUpdate(BaseModel):
    public_sheet_url: Optional[str] = Field(None, max_length=1024)
    locked: bool = True


@router.get("")
def get_teams(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": team_service.list_teams(db)}


@router.post("", status_code=201)
def create_team(payload: TeamCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    existing = db.scalar(select(Team).where(Team.name == payload.name.strip()))
    if existing is not None:
        raise HTTPException(409, "Tên Team đã tồn tại")
    clean_url = (payload.sheet_url or "").strip() or None
    team = Team(
        name=payload.name.strip(),
        company_name=(payload.company_name or "").strip() or None,
        sheet_url=clean_url,
        spreadsheet_id=team_service._extract_spreadsheet_id_safe(clean_url),
        group_chat_id=(payload.group_chat_id or "").strip() or None,
        partner_leader_ids_json=team_service.serialize_partner_leader_ids(payload.partner_leader_ids),
        note=(payload.note or "").strip() or None,
        is_active=payload.is_active,
    )
    db.add(team)
    db.flush()
    sync_res = team_service.try_auto_sync_team_sheet_links(db, team.id) if clean_url else None
    db.commit()
    return {"id": team.id, "name": team.name, "sync": sync_res}


@router.get("/{team_id}")
def get_team(team_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return team_service.get_team_detail(db, team_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.patch("/{team_id}")
def update_team(team_id: int, payload: TeamUpdate, db: Session = Depends(get_db)) -> dict[str, Any]:
    team = db.get(Team, team_id)
    if team is None:
        raise HTTPException(404, "Không tìm thấy Team")

    sheet_changed = False
    if payload.name is not None:
        team.name = payload.name.strip()
    if payload.company_name is not None:
        team.company_name = payload.company_name.strip() or None
    if payload.sheet_url is not None:
        clean_url = payload.sheet_url.strip() or None
        sheet_changed = clean_url != team.sheet_url
        team.sheet_url = clean_url
        team.spreadsheet_id = team_service._extract_spreadsheet_id_safe(clean_url)
    if payload.group_chat_id is not None:
        team.group_chat_id = payload.group_chat_id.strip() or None
    if payload.partner_leader_ids is not None:
        team.partner_leader_ids_json = team_service.serialize_partner_leader_ids(payload.partner_leader_ids)
    if payload.note is not None:
        team.note = payload.note.strip() or None
    if payload.is_active is not None:
        team.is_active = payload.is_active

    db.flush()
    sync_res = team_service.try_auto_sync_team_sheet_links(db, team.id) if (sheet_changed and team.sheet_url) else None
    db.commit()
    return {"id": team.id, "name": team.name, "sync": sync_res}


@router.put("/{team_id}/customers")
def set_team_customers(
    team_id: int,
    payload: TeamCustomersAssign,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    team = db.get(Team, team_id)
    if team is None:
        raise HTTPException(404, "Không tìm thấy Team")

    target_set = set(payload.customer_ids)
    current_members = db.scalars(select(Customer).where(Customer.team_id == team_id)).all()
    for c in current_members:
        if c.id not in target_set:
            c.team_id = None

    if target_set:
        for c in db.scalars(select(Customer).where(Customer.id.in_(target_set))).all():
            c.team_id = team_id

    db.flush()
    staff_crm.sync_staff_telegram_scope(db)
    sync_res = team_service.try_auto_sync_team_sheet_links(db, team.id) if team.sheet_url else None
    db.commit()
    return {"team_id": team_id, "customers_count": len(target_set), "sync": sync_res}


@router.delete("/{team_id}/customers/{customer_id}")
def remove_team_customer(
    team_id: int,
    customer_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    team = db.get(Team, team_id)
    if team is None:
        raise HTTPException(404, "Không tìm thấy Team")
    cust = db.get(Customer, customer_id)
    if cust is None or cust.team_id != team_id:
        raise HTTPException(404, "Khách hàng không thuộc Team này")
    cust.team_id = None
    db.flush()
    staff_crm.sync_staff_telegram_scope(db)
    db.commit()
    return {"status": "REMOVED", "team_id": team_id, "customer_id": customer_id}


@router.post("/{team_id}/sync-sheet-links")
def sync_team_sheets(
    team_id: int,
    month: Optional[int] = Query(None, ge=1, le=12),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        res = team_service.sync_team_sheet_links(db, team_id, month=month)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except SheetsAuthError as exc:
        raise HTTPException(
            403,
            f"Chưa có quyền đọc Google Sheet Team ({exc}). Vui lòng share file Google Sheet cho email Service Account (quyền Xem hoặc Chỉnh sửa).",
        ) from None
    except SheetsAPIError as exc:
        raise HTTPException(
            400,
            f"Không đọc được Google Sheet Team ({exc}). Hãy kiểm tra lại link Sheet Team và quyền share cho email Service Account.",
        ) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    db.commit()
    return res


@router.patch("/{team_id}/customers/{customer_id}/sheet-link")
def set_customer_sheet_view_link(
    team_id: int,
    customer_id: int,
    payload: CustomerSheetLinkUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cust = db.get(Customer, customer_id)
    if cust is None:
        raise HTTPException(404, "Không tìm thấy khách hàng")
    clean_url = (payload.public_sheet_url or "").strip() or None
    cust.public_sheet_url = clean_url
    cust.public_sheet_url_source = "MANUAL" if clean_url else None
    cust.public_sheet_url_locked = bool(payload.locked and clean_url)
    db.commit()
    return {
        "customer_id": cust.id,
        "public_sheet_url": cust.public_sheet_url,
        "public_sheet_url_source": cust.public_sheet_url_source,
        "public_sheet_url_locked": cust.public_sheet_url_locked,
    }
