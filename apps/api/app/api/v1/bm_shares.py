from typing import Literal
import re

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.v1.official_marketing import DB, Identifier, Task
from app.core.security import get_current_staff, has_permission, log_staff_action, resolve_staff_scope
from app.models.bm_share import BmShareRequest
from app.models.staff import StaffUser
from app.models.via import SyncedAdAccount, SyncedBM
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
    scope = resolve_staff_scope(db, staff)
    if not scope["is_admin"] and not (revoke and service.can_revoke_locally(row)):
        from app.models import AdAccount
        ad = db.get(AdAccount, row.ad_account_id)
        synced = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == ad.meta_ad_account_id.removeprefix("act_"))) if ad else None
        assert_shared_account_scope(synced, scope["customer_ids"])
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


def assert_shared_account_scope(account, customer_ids):
    from app.services.customer_campaign_spend import member_ids
    if account and not member_ids(account).issubset(set(customer_ids)):
        raise HTTPException(403, "TKQC chạy chung có khách ngoài phạm vi; cần Admin xử lý quyền Meta toàn tài khoản.")


@router.post("")
def share(
    payload: ShareRequest,
    db: DB,
    background_tasks: BackgroundTasks,
    staff: StaffUser = Depends(get_current_staff),
):
    if not has_permission(staff, "can_share_bm"):
        raise HTTPException(403, "Tài khoản không có quyền chia sẻ BM (can_share_bm).")
    scope = resolve_staff_scope(db, staff)
    if not scope["is_admin"]:
        allowed_customers = set(scope["customer_ids"])
        if payload.customer_id not in allowed_customers:
            raise HTTPException(403, "Khách hàng nằm ngoài phạm vi được phân công.")
        if "MANAGE" in payload.tasks:
            raise HTTPException(403, "Nhân viên chỉ được phép gán quyền ADVERTISE và ANALYZE.")
        act_id = payload.ad_account_id.removeprefix("act_")
        synced = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([act_id, f"act_{act_id}"])))
        if not synced or synced.customer_id not in allowed_customers:
            raise HTTPException(403, "TKQC thuộc khách hàng ngoài phạm vi được phân công.")
        assert_shared_account_scope(synced, allowed_customers)
        if payload.business_id not in {synced.bm_id, synced.owner_bm_id}:
            raise HTTPException(403, "BM nguồn nằm ngoài phạm vi được phân công.")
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


@router.get("/bms")
def share_bms(db: DB, staff: StaffUser = Depends(get_current_staff)):
    scope = resolve_staff_scope(db, staff)
    if scope["is_admin"]:
        bms = db.scalars(select(SyncedBM).order_by(SyncedBM.is_primary_rental.desc(), SyncedBM.id.desc())).all()
    else:
        allowed_customers = set(scope["customer_ids"])
        bm_ids = set()
        if allowed_customers:
            for acc in db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.customer_id.in_(allowed_customers))).all():
                if acc.bm_id:
                    bm_ids.add(acc.bm_id)
                if acc.owner_bm_id:
                    bm_ids.add(acc.owner_bm_id)
        all_bms = db.scalars(select(SyncedBM).order_by(SyncedBM.is_primary_rental.desc(), SyncedBM.id.desc())).all()
        bms = [b for b in all_bms if b.bm_id in bm_ids]
    return [{"bm_id": b.bm_id, "name": b.name, "is_primary_rental": b.is_primary_rental, "status": b.status} for b in bms]


@router.get("")
def history(db: DB, staff: StaffUser = Depends(get_current_staff), customer_id: int | None = None, status: Status | None = None,
            limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)):
    scope = resolve_staff_scope(db, staff)
    query = select(BmShareRequest).order_by(BmShareRequest.id.desc())
    if not scope["is_admin"]:
        allowed_customers = set(scope["customer_ids"])
        if customer_id is not None and customer_id not in allowed_customers:
            raise HTTPException(403, "Khách hàng nằm ngoài phạm vi được phân công.")
        if not allowed_customers:
            return {"items": []}
        query = query.where(BmShareRequest.customer_id.in_(allowed_customers))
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
def verify(request_id: int, db: DB, background_tasks: BackgroundTasks, staff: StaffUser = Depends(get_current_staff)):
    if not has_permission(staff, "can_share_bm"):
        raise HTTPException(403, "Tài khoản không có quyền kiểm tra yêu cầu chia sẻ BM.")
    row = get_request(db, request_id)
    scope = resolve_staff_scope(db, staff)
    if not scope["is_admin"] and row.customer_id not in set(scope["customer_ids"]):
        raise HTTPException(403, "Yêu cầu nằm ngoài phạm vi khách hàng được phân công.")
    row = execute(db, row, staff)
    if row.status in {"PENDING_ACCEPT", "ASSIGNED"} and (row.pending_outbox_id or row.assigned_outbox_id):
        background_tasks.add_task(service.deliver_share_notices_background)
    return service.serialize(db, row)


@router.post("/{request_id}/revoke")
def revoke(request_id: int, db: DB, staff: StaffUser = Depends(get_current_staff)):
    if not has_permission(staff, "can_revoke_bm"):
        raise HTTPException(403, "Tài khoản không có quyền thu hồi chia sẻ BM (can_revoke_bm).")
    row = get_request(db, request_id)
    scope = resolve_staff_scope(db, staff)
    if not scope["is_admin"] and row.customer_id not in set(scope["customer_ids"]):
        raise HTTPException(403, "Yêu cầu nằm ngoài phạm vi khách hàng được phân công.")
    return service.serialize(db, execute(db, row, staff, revoke=True))
