from typing import Literal
import re

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.v1.official_marketing import DB, Operator, Identifier, Task
from app.models.bm_share import BmShareRequest
from app.core.security import log_staff_action
from app.services import bm_shares as service

router = APIRouter(prefix="/ad-accounts/share-bm", tags=["bm-share-requests"])
Status = Literal["PENDING_ACCEPT", "ASSIGNED", "FAILED", "REVOKED", "EXPIRED"]


class ShareRequest(BaseModel):
    customer_id: int = Field(gt=0)
    ad_account_id: Identifier
    business_id: Identifier
    share_mode: Literal["email", "partner_bm"]
    target_value: str = Field(min_length=1, max_length=254)
    role: Literal["EMPLOYEE"] = "EMPLOYEE"
    tasks: list[Task] = Field(default_factory=lambda: ["ADVERTISE", "ANALYZE"], min_length=1, max_length=3)

    @field_validator("ad_account_id", "business_id", mode="before")
    @classmethod
    def normalize_id(cls, value):
        return str(value).strip().removeprefix("act_")

    @model_validator(mode="after")
    def normalize_target(self):
        self.target_value = self.target_value.strip().casefold()
        self.tasks = sorted(set(self.tasks))
        if self.share_mode == "email":
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.target_value):
                raise ValueError("Email nhận quyền không hợp lệ.")
        elif not re.fullmatch(r"[0-9]{1,32}", self.target_value) or self.target_value == self.business_id:
            raise ValueError("BM ID đối tác không hợp lệ hoặc trùng BM nguồn.")
        return self


def execute(db, row, staff, *, revoke=False):
    try:
        service.guard(service.request_target_ids(db, row))
        if row.status == "REVOKED" or (row.status in {"EXPIRED", "ASSIGNED"} and not revoke):
            return row
        log_staff_action(db, staff, "REVOKE_BM_SHARE" if revoke else "VERIFY_BM_SHARE", detail=f"request:{row.id}")
        if revoke and service.can_revoke_locally(row):
            return service.process(db, row.id, None, revoke=True)
        db.commit()
        with service.share_connector(db, row, staff, revoke=revoke) as graph:
            return service.process(db, row.id, graph, revoke=revoke)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        row.error_code = getattr(exc, "code", "CONNECTION"); row.error_message = str(exc)
        if row.status != "ASSIGNED":
            row.status = "FAILED"
        db.commit()
        return row


@router.post("")
def share(payload: ShareRequest, db: DB, staff: Operator, background_tasks: BackgroundTasks):
    try:
        row = service.create(db, payload, staff)
        if row.attempts == 0:
            row = execute(db, row, staff)
        if row.status in {"PENDING_ACCEPT", "ASSIGNED"} and (row.pending_outbox_id or row.assigned_outbox_id):
            background_tasks.add_task(service.deliver_share_notices_background)
        return service.serialize(db, row)
    except PermissionError as exc:
        db.rollback(); raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        db.rollback(); raise HTTPException(409, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback(); raise HTTPException(409, "TKQC/yêu cầu đang được cập nhật. Tải lại trước khi thử.") from exc


@router.get("")
def history(db: DB, staff: Operator, customer_id: int | None = None, status: Status | None = None,
            limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)):
    query = select(BmShareRequest).order_by(BmShareRequest.id.desc())
    if customer_id is not None:
        query = query.where(BmShareRequest.customer_id == customer_id)
    if status:
        query = query.where(BmShareRequest.status == status)
    return {"items": [service.serialize(db, row) for row in db.scalars(query.offset(offset).limit(limit)).all()]}


def get_request(db, request_id):
    row = db.get(BmShareRequest, request_id)
    if not row:
        raise HTTPException(404, "Không tìm thấy yêu cầu chia sẻ.")
    return row


@router.post("/{request_id}/verify")
def verify(request_id: int, db: DB, staff: Operator, background_tasks: BackgroundTasks):
    row = execute(db, get_request(db, request_id), staff)
    if row.status in {"PENDING_ACCEPT", "ASSIGNED"} and (row.pending_outbox_id or row.assigned_outbox_id):
        background_tasks.add_task(service.deliver_share_notices_background)
    return service.serialize(db, row)


@router.post("/{request_id}/revoke")
def revoke(request_id: int, db: DB, staff: Operator):
    return service.serialize(db, execute(db, get_request(db, request_id), staff, revoke=True))
