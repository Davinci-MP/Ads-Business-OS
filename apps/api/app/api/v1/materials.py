"""D-113: API Kho & bán nguyên liệu. OWNER/ADMIN toàn quyền; Staff chỉ bán hàng + VIA/TKQC trong phạm vi khách được giao."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo
from typing import Any, Callable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.orm import Session

from app.core.security import get_current_staff, has_permission, is_admin_staff, require_owner
from app.db import get_db
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.materials import (
    MaterialAdAccountAssignment, MaterialBuyer, MaterialFundEntry, MaterialPurchase, MaterialSale, MaterialVia,
)
from app.models.staff import StaffUser
from app.services import materials as svc
from app.services import materials_import as importer


class _MaterialsRoute(APIRoute):
    """Đổi MaterialsError thành HTTP lỗi tiếng Việt có mã rõ ràng."""

    def get_route_handler(self) -> Callable:
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except svc.MaterialsError as exc:
                raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

        return handler


router = APIRouter(prefix="/materials", tags=["materials"], route_class=_MaterialsRoute)


def require_materials_manager(current: StaffUser = Depends(get_current_staff)) -> StaffUser:
    """D-117: OWNER/ADMIN hoặc Staff được Admin bật can_manage_materials dùng toàn bộ nghiệp vụ /materials."""
    if not has_permission(current, "can_manage_materials"):
        raise HTTPException(403, "Bạn chưa được cấp quyền dùng Kho & Bán nguyên liệu.")
    return current


Staff = Depends(require_materials_manager)  # tên giữ lại cho gọn: người dùng nghiệp vụ /materials
Admin = Depends(require_materials_manager)  # trước đây admin-only; nay cả Staff có quyền (trừ AdminOnly bên dưới)
AdminOnly = Depends(require_owner)  # chỉ OWNER/ADMIN: staff-access và audit-logs
Kind = Literal["ALL", "CRM", "RETAIL"]


# ------------------------------------------------------------------ phạm vi (D-117)
def _scope_ids(db: Session, user: StaffUser) -> Optional[set[int]]:
    """Người dùng /materials thấy toàn bộ kho/đơn/công nợ của module: không giới hạn theo khách CRM được giao (None = không lọc)."""
    return None


def _scoped(stmt, model, ids: Optional[set[int]]):
    """Staff thấy dòng khách lẻ/chưa gán khách và dòng khách CRM nằm trong phạm vi được giao."""
    if ids is None:
        return stmt
    return stmt.where(or_(model.customer_id.is_(None), model.customer_id.in_(ids)))


def _check_party_scope(customer_id: Optional[int], ids: Optional[set[int]]) -> None:
    if ids is not None and customer_id and customer_id not in ids:
        raise HTTPException(403, "Khách CRM này nằm ngoài phạm vi bạn được phân công.")


def _kind_filter(stmt, model, kind: str):
    if kind == "CRM":
        return stmt.where(model.customer_id.is_not(None))
    if kind == "RETAIL":
        return stmt.where(model.buyer_id.is_not(None))
    return stmt


def _owned(db: Session, model, row_id: int, ids: Optional[set[int]]):
    row = db.get(model, row_id)
    if row is None:
        raise HTTPException(404, "Không tìm thấy bản ghi.")
    _check_party_scope(getattr(row, "customer_id", None), ids)
    return row


def _dt(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


# ------------------------------------------------------------------ settings & report
class RateBody(BaseModel):
    rate: Decimal = Field(..., gt=0)
    month: Optional[str] = None


@router.get("/settings")
def get_settings(month: Optional[str] = None, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    return {"usd_to_vnd_rate": svc.plain(svc.get_rate(db, svc.check_month(month))), "default_rate": svc.plain(svc.DEFAULT_RATE)}


@router.put("/settings/rate")
def put_rate(body: RateBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    value = svc.set_rate(db, body.rate, month=svc.check_month(body.month), actor=user.username)
    db.commit()
    return {"usd_to_vnd_rate": svc.plain(value), "month": body.month}


@router.get("/report")
def report(month: str = Query("ALL"), exchange_rate: Optional[Decimal] = Query(None, gt=0),
           db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    key = svc.check_month(month)
    rate = exchange_rate if exchange_rate is not None else svc.get_rate(db, key)
    return svc.build_report(db, key, rate)


# ------------------------------------------------------------------ buyers
class BuyerBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    contact: Optional[str] = Field(None, max_length=255)
    note: Optional[str] = None


class BuyerPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    contact: Optional[str] = Field(None, max_length=255)
    note: Optional[str] = None


class LinkCustomerBody(BaseModel):
    customer_id: int = Field(..., ge=1)


def _buyer_out(b: MaterialBuyer) -> dict[str, Any]:
    return {"id": b.id, "name": b.name, "contact": b.contact, "note": b.note, "linked_customer_id": b.linked_customer_id,
            "created_at": _dt(b.created_at)}


@router.get("/buyers")
def list_buyers(q: Optional[str] = None, db: Session = Depends(get_db), user: StaffUser = Staff) -> list[dict[str, Any]]:
    stmt = select(MaterialBuyer).order_by(MaterialBuyer.name)
    if q:
        stmt = stmt.where(MaterialBuyer.name_key.contains(svc.name_key(q)))
    return [_buyer_out(b) for b in db.scalars(stmt.limit(500))]


@router.post("/buyers", status_code=201)
def create_buyer(body: BuyerBody, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    if db.scalar(select(MaterialBuyer.id).where(MaterialBuyer.name_key == svc.name_key(body.name))):
        raise HTTPException(409, "Khách lẻ này đã có trong danh bạ.")
    buyer = svc.get_or_create_buyer(db, body.name, contact=body.contact)
    buyer.note = body.note
    svc.audit(db, user.username, "MATERIAL_BUYER_CREATED", "material_buyer", buyer.id, {"name": buyer.name})
    db.commit()
    return _buyer_out(buyer)


@router.patch("/buyers/{buyer_id}")
def patch_buyer(buyer_id: int, body: BuyerPatch, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    buyer = db.get(MaterialBuyer, buyer_id)
    if buyer is None:
        raise HTTPException(404, "Không tìm thấy khách lẻ.")
    if body.name is not None:
        key = svc.name_key(body.name)
        clash = db.scalar(select(MaterialBuyer.id).where(MaterialBuyer.name_key == key, MaterialBuyer.id != buyer.id))
        if clash:
            raise HTTPException(409, "Tên khách lẻ đã tồn tại.")
        buyer.name, buyer.name_key = body.name.strip(), key
    for field in ("contact", "note"):
        if field in body.model_fields_set:
            setattr(buyer, field, getattr(body, field))
    svc.audit(db, user.username, "MATERIAL_BUYER_UPDATED", "material_buyer", buyer.id, body.model_dump(exclude_unset=True))
    db.commit()
    return _buyer_out(buyer)


@router.post("/buyers/{buyer_id}/link-customer")
def link_buyer_customer(buyer_id: int, body: LinkCustomerBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    """Nâng khách lẻ thành khách CRM: chuyển mọi dòng sang customer_id, giữ lại buyer + liên kết để truy vết."""
    buyer = db.get(MaterialBuyer, buyer_id)
    if buyer is None:
        raise HTTPException(404, "Không tìm thấy khách lẻ.")
    if db.get(Customer, body.customer_id) is None:
        raise HTTPException(404, "Không tìm thấy khách CRM.")
    moved: dict[str, int] = {}
    for label, model in (("sales", MaterialSale), ("vias", MaterialVia), ("assignments", MaterialAdAccountAssignment)):
        rows = db.scalars(select(model).where(model.buyer_id == buyer.id)).all()
        for row in rows:
            row.customer_id, row.buyer_id = body.customer_id, None
        moved[label] = len(rows)
    buyer.linked_customer_id = body.customer_id
    svc.audit(db, user.username, "MATERIAL_BUYER_LINKED", "material_buyer", buyer.id, {"customer_id": body.customer_id, "moved": moved})
    db.commit()
    return {**_buyer_out(buyer), "moved": moved}


# ------------------------------------------------------------------ VIA
class ViaBody(BaseModel):
    fb_uid: str = Field(..., min_length=3, max_length=64)
    status: Literal["LIVE", "DIE"] = "LIVE"
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)
    buyer_name: Optional[str] = None
    fb_password: Optional[str] = None
    two_fa: Optional[str] = None
    email: Optional[str] = Field(None, max_length=255)
    email_password: Optional[str] = None
    backup_email: Optional[str] = Field(None, max_length=255)
    cookie: Optional[str] = None
    token: Optional[str] = None
    note: Optional[str] = None


class ViaPatch(BaseModel):
    status: Optional[Literal["LIVE", "DIE"]] = None
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)
    buyer_name: Optional[str] = None
    fb_password: Optional[str] = None
    two_fa: Optional[str] = None
    email: Optional[str] = Field(None, max_length=255)
    email_password: Optional[str] = None
    backup_email: Optional[str] = Field(None, max_length=255)
    cookie: Optional[str] = None
    token: Optional[str] = None
    note: Optional[str] = None
    clear_party: bool = False


@router.get("/vias")
def list_vias(status: Optional[Literal["LIVE", "DIE"]] = None, kind: Kind = "ALL", customer_id: Optional[int] = None,
              buyer_id: Optional[int] = None, q: Optional[str] = None, limit: int = Query(500, ge=1, le=2000),
              db: Session = Depends(get_db), user: StaffUser = Staff) -> list[dict[str, Any]]:
    ids = _scope_ids(db, user)
    stmt = _kind_filter(_scoped(select(MaterialVia), MaterialVia, ids), MaterialVia, kind)
    if status:
        stmt = stmt.where(MaterialVia.status == status)
    if customer_id:
        stmt = stmt.where(MaterialVia.customer_id == customer_id)
    if buyer_id:
        stmt = stmt.where(MaterialVia.buyer_id == buyer_id)
    if q:
        stmt = stmt.where(MaterialVia.fb_uid.contains(q.strip()))
    rows = db.scalars(stmt.order_by(MaterialVia.id.desc()).limit(limit)).all()
    labels = svc.buyer_labels(db, rows)
    return [svc.serialize_via(v, labels) for v in rows]


@router.post("/vias", status_code=201)
def create_via(body: ViaBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    uid = body.fb_uid.strip()
    if db.scalar(select(MaterialVia.id).where(MaterialVia.fb_uid == uid)):
        raise HTTPException(409, "UID VIA này đã tồn tại.")
    cid, bid = svc.resolve_party(db, customer_id=body.customer_id, buyer_id=body.buyer_id, buyer_name=body.buyer_name, required=False)
    via = MaterialVia(fb_uid=uid, status=body.status, customer_id=cid, buyer_id=bid, email=body.email, backup_email=body.backup_email, note=body.note)
    svc.apply_via_secrets(via, body.model_dump())
    db.add(via)
    db.flush()
    svc.audit(db, user.username, "MATERIAL_VIA_CREATED", "material_via", via.id, {"fb_uid": uid, "status": via.status})
    db.commit()
    return svc.serialize_via(via, svc.buyer_labels(db, [via]))


@router.patch("/vias/{via_id}")
def patch_via(via_id: int, body: ViaPatch, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    via = db.get(MaterialVia, via_id)
    if via is None:
        raise HTTPException(404, "Không tìm thấy VIA.")
    data = body.model_dump(exclude_unset=True)
    changes: dict[str, Any] = {}
    for field in ("status", "email", "backup_email", "note"):
        if field in data:
            if getattr(via, field) != data[field]:
                changes[field] = {"before": getattr(via, field), "after": data[field]}
            setattr(via, field, data[field])
    before_party = (via.customer_id, via.buyer_id)
    if body.clear_party:
        via.customer_id = via.buyer_id = None
    elif {"customer_id", "buyer_id", "buyer_name"} & set(data):
        via.customer_id, via.buyer_id = svc.resolve_party(db, customer_id=body.customer_id, buyer_id=body.buyer_id,
                                                          buyer_name=body.buyer_name, required=False)
    svc.apply_via_secrets(via, data)
    if before_party != (via.customer_id, via.buyer_id):
        changes["party"] = {"before": {"customer_id": before_party[0], "buyer_id": before_party[1]}, "after": {"customer_id": via.customer_id, "buyer_id": via.buyer_id}}
    # AuditLog chỉ ghi tên trường đã đổi + trước/sau của trường KHÔNG nhạy cảm; KHÔNG ghi giá trị bí mật.
    svc.audit(db, user.username, "MATERIAL_VIA_UPDATED", "material_via", via.id, {
        "fb_uid": via.fb_uid, "fields": sorted(k for k in data if k != "clear_party"), "changes": changes})
    db.commit()
    return svc.serialize_via(via, svc.buyer_labels(db, [via]))


class ViaImportBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=400_000)
    ad_accounts_text: str = Field("", max_length=100_000)  # ô `TKQC đi kèm`: dòng n ứng với dòng n của `text`


@router.post("/vias/import-text")
def import_via_text(body: ViaImportBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    """Dán dàn VIA `UID|MK|2FA|HOTMAIL|PASS_MAIL|MAIL_BACKUP|COOKIE|TOKEN[|ID_TKQC]`; upsert theo fb_uid, mã hóa Fernet.
    ID TKQC đi kèm tự upsert sang Tab 4 (cấp phát). D-117: OWNER/ADMIN hoặc Staff có can_manage_materials."""
    result = svc.import_via_text(db, body.text, actor=user.username, ad_accounts_text=body.ad_accounts_text)
    db.commit()
    return result


def _scoped_vias(db: Session, user: StaffUser, via_ids: list[int]) -> list[MaterialVia]:
    ids = list(dict.fromkeys(via_ids))
    rows = db.scalars(select(MaterialVia).where(MaterialVia.id.in_(ids))).all()
    if len(rows) != len(ids):
        raise HTTPException(404, "Có VIA không tồn tại.")
    scope = _scope_ids(db, user)
    for via in rows:
        _check_party_scope(via.customer_id, scope)  # Staff không đụng VIA của khách CRM ngoài phạm vi
    return rows


class CheckLiveBody(BaseModel):
    via_ids: list[int] = Field(..., min_length=1, max_length=svc.MAX_CHECK_BATCH)


@router.post("/vias/check-live")
def check_live_vias(body: CheckLiveBody, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    """Chỉ gọi ảnh đại diện công khai theo fb_uid; không gửi cookie/token/mật khẩu. Lỗi mạng → UNKNOWN, giữ trạng thái cũ."""
    result = svc.check_live(db, _scoped_vias(db, user, body.via_ids), actor=user.username)
    db.commit()
    return result


class SellViasBody(BaseModel):
    via_ids: list[int] = Field(..., min_length=1, max_length=500)
    sale_date: date
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)
    buyer_name: Optional[str] = None
    unit_price_usd: Decimal = Field(..., gt=0)
    payment_status: Literal["PAID", "UNPAID"] = "UNPAID"
    note: Optional[str] = None


@router.post("/vias/sell")
def sell_vias(body: SellViasBody, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    scope = _scope_ids(db, user)
    _check_party_scope(body.customer_id, scope)
    vias = _scoped_vias(db, user, body.via_ids)
    sale = svc.sell_vias(db, vias, sale_date=body.sale_date, customer_id=body.customer_id, buyer_id=body.buyer_id, buyer_name=body.buyer_name,
                         unit_price_usd=body.unit_price_usd, payment_status=body.payment_status, note=body.note, actor=user.username)
    db.commit()  # gán khách + đơn bán + AuditLog trong 1 transaction; lỗi ở trên → không commit gì
    labels = svc.buyer_labels(db, vias)
    return {"sale": _sale_out(sale, svc.buyer_labels(db, [sale])), "vias": [svc.serialize_via(v, labels) for v in vias]}


class ExportBody(BaseModel):
    via_ids: list[int] = Field(..., min_length=1, max_length=500)
    format: Literal["full", "compact"] = "full"


@router.post("/vias/export")
def export_vias(body: ExportBody, db: Session = Depends(get_db), user: StaffUser = Staff) -> Response:
    """File .txt UTF-8 đủ trường (đã giải mã Fernet). OWNER/ADMIN hoặc Staff có can_manage_materials, Staff chỉ trong phạm vi.
    AuditLog chỉ ghi người xuất, số lượng, via_ids và thời điểm — KHÔNG ghi giá trị bí mật."""
    vias = _scoped_vias(db, user, body.via_ids)
    content = svc.export_via_lines(vias, body.format)
    now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    svc.audit(db, user.username, "MATERIAL_VIA_EXPORTED", "material_via", "bulk",
              {"count": len(vias), "via_ids": [v.id for v in vias], "format": body.format, "exported_at": now.isoformat()})
    db.commit()
    return Response(content=content, media_type="text/plain; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="via-export-{now:%Y%m%d-%H%M}.txt"', "Cache-Control": "no-store"})


@router.get("/staff-access")
def list_staff_access(db: Session = Depends(get_db), user: StaffUser = AdminOnly) -> list[dict[str, Any]]:
    """Danh sách Staff (không phải OWNER/ADMIN) kèm cờ can_manage_materials."""
    rows = db.scalars(select(StaffUser).where(StaffUser.is_active.is_(True)).order_by(StaffUser.username)).all()
    return [{"id": u.id, "username": u.username, "full_name": u.full_name, "role": u.role,
             "enabled": "can_manage_materials" in (u.permissions or [])} for u in rows if not is_admin_staff(u)]


class StaffAccessBody(BaseModel):
    enabled: bool


@router.put("/staff-access/{user_id}")
def set_staff_access(user_id: int, body: StaffAccessBody, db: Session = Depends(get_db), user: StaffUser = AdminOnly) -> dict[str, Any]:
    target = db.get(StaffUser, user_id)
    if target is None:
        raise HTTPException(404, "Không tìm thấy nhân viên.")
    if is_admin_staff(target):
        raise HTTPException(422, "OWNER/ADMIN luôn có quyền dùng Kho nguyên liệu.")
    current = list(target.permissions or [])
    before = "can_manage_materials" in current
    updated = sorted((set(current) | {"can_manage_materials"}) if body.enabled else (set(current) - {"can_manage_materials"}))
    target.permissions = updated  # gán list mới để SQLAlchemy ghi nhận thay đổi JSON
    svc.audit(db, user.username, "MATERIAL_STAFF_ACCESS_CHANGED", "staff_user", target.id,
              {"username": target.username, "before": before, "after": body.enabled})
    db.commit()
    return {"id": target.id, "username": target.username, "enabled": body.enabled}


@router.post("/vias/{via_id}/reveal")
def reveal_via(via_id: int, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    """Chỉ OWNER/ADMIN. Giải mã đúng 1 bản ghi và luôn ghi AuditLog (không ghi giá trị)."""
    via = db.get(MaterialVia, via_id)
    if via is None:
        raise HTTPException(404, "Không tìm thấy VIA.")
    data = svc.reveal_via(via)
    svc.audit(db, user.username, "MATERIAL_VIA_REVEALED", "material_via", via.id, {"fb_uid": via.fb_uid})
    db.commit()
    return data


# ------------------------------------------------------------------ TKQC đã cấp
class AssignmentBody(BaseModel):
    assigned_date: Optional[date] = None
    via_fb_uid: Optional[str] = Field(None, max_length=64)
    ad_account_id: str = Field(..., min_length=3, max_length=64)
    account_name: Optional[str] = Field(None, max_length=255)
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)
    buyer_name: Optional[str] = None
    status: Literal["LIVE", "DIE"] = "LIVE"
    flag_note: Optional[str] = Field(None, max_length=64)


class AssignmentPatch(BaseModel):
    assigned_date: Optional[date] = None
    via_fb_uid: Optional[str] = Field(None, max_length=64)
    account_name: Optional[str] = Field(None, max_length=255)
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)
    buyer_name: Optional[str] = None
    status: Optional[Literal["LIVE", "DIE"]] = None
    flag_note: Optional[str] = Field(None, max_length=64)


def _assignment_out(a: MaterialAdAccountAssignment, labels: dict[str, str], crm: dict[str, str]) -> dict[str, Any]:
    return {"id": a.id, "assigned_date": a.assigned_date.isoformat() if a.assigned_date else None, "via_fb_uid": a.via_fb_uid,
            "via_id": a.via_id, "ad_account_id": a.ad_account_id, "account_name": a.account_name, "customer_id": a.customer_id,
            "buyer_id": a.buyer_id, "buyer_label": labels.get(svc.buyer_key(a.customer_id, a.buyer_id) or ""), "status": a.status,
            "flag_note": a.flag_note, "crm_live_status": crm.get(svc.normalize_act_id(a.ad_account_id)),
            "status_mismatch": bool(crm.get(svc.normalize_act_id(a.ad_account_id)) and crm[svc.normalize_act_id(a.ad_account_id)] != a.status)}


def _assignments_out(db: Session, rows: list[MaterialAdAccountAssignment]) -> list[dict[str, Any]]:
    labels = svc.buyer_labels(db, rows)
    crm = svc.crm_status_map(db, [r.ad_account_id for r in rows])
    return [_assignment_out(r, labels, crm) for r in rows]


@router.get("/assignments")
def list_assignments(status: Optional[Literal["LIVE", "DIE"]] = None, kind: Kind = "ALL", customer_id: Optional[int] = None,
                     buyer_id: Optional[int] = None, via_fb_uid: Optional[str] = None, q: Optional[str] = None,
                     limit: int = Query(500, ge=1, le=2000), db: Session = Depends(get_db), user: StaffUser = Staff) -> list[dict[str, Any]]:
    M = MaterialAdAccountAssignment
    stmt = _kind_filter(_scoped(select(M), M, _scope_ids(db, user)), M, kind)
    if status:
        stmt = stmt.where(M.status == status)
    if customer_id:
        stmt = stmt.where(M.customer_id == customer_id)
    if buyer_id:
        stmt = stmt.where(M.buyer_id == buyer_id)
    if via_fb_uid:
        stmt = stmt.where(M.via_fb_uid == via_fb_uid.strip())
    if q:
        stmt = stmt.where(M.ad_account_id.contains(svc.normalize_act_id(q)))
    return _assignments_out(db, db.scalars(stmt.order_by(M.assigned_date.desc(), M.id.desc()).limit(limit)).all())


@router.post("/assignments", status_code=201)
def create_assignment(body: AssignmentBody, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    ids = _scope_ids(db, user)
    _check_party_scope(body.customer_id, ids)
    cid, bid = svc.resolve_party(db, customer_id=body.customer_id, buyer_id=body.buyer_id, buyer_name=body.buyer_name, required=False)
    uid = (body.via_fb_uid or "").strip() or None
    via = db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == uid)) if uid else None
    row = MaterialAdAccountAssignment(
        assigned_date=body.assigned_date, via_fb_uid=uid, via_id=via.id if via else None, ad_account_id=svc.normalize_act_id(body.ad_account_id),
        account_name=body.account_name, customer_id=cid, buyer_id=bid, status=body.status, flag_note=body.flag_note)
    db.add(row)
    db.flush()
    svc.audit(db, user.username, "MATERIAL_ASSIGNMENT_CREATED", "material_assignment", row.id, {"ad_account_id": row.ad_account_id})
    db.commit()
    return _assignments_out(db, [row])[0]


class AssignmentImportBody(BaseModel):
    raw_text: str = Field(..., min_length=1, max_length=400_000)
    default_date: Optional[date] = None
    default_status: Literal["LIVE", "DIE"] = "LIVE"
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)


@router.post("/assignments/import")
def import_assignments(body: AssignmentImportBody, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    """Import hàng loạt ID TKQC mua riêng (không kèm VIA). Upsert theo ad_account_id, không ghi đè khách đã gán."""
    _check_party_scope(body.customer_id, _scope_ids(db, user))
    result = svc.import_assignment_text(db, body.raw_text, actor=user.username, default_date=body.default_date,
                                        default_status=body.default_status, customer_id=body.customer_id, buyer_id=body.buyer_id)
    db.commit()
    return result


@router.patch("/assignments/{row_id}")
def patch_assignment(row_id: int, body: AssignmentPatch, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    ids = _scope_ids(db, user)
    row = _owned(db, MaterialAdAccountAssignment, row_id, ids)
    data = body.model_dump(exclude_unset=True)
    _check_party_scope(body.customer_id, ids)
    changes: dict[str, Any] = {}
    for field in ("assigned_date", "account_name", "status", "flag_note"):
        if field in data:
            old = getattr(row, field)
            if old != data[field]:
                changes[field] = {"before": old.isoformat() if isinstance(old, date) else old,
                                  "after": data[field].isoformat() if isinstance(data[field], date) else data[field]}
            setattr(row, field, data[field])
    if "via_fb_uid" in data:
        uid = (data["via_fb_uid"] or "").strip() or None
        via = db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == uid)) if uid else None
        row.via_fb_uid, row.via_id = uid, via.id if via else None
    if {"customer_id", "buyer_id", "buyer_name"} & set(data):
        row.customer_id, row.buyer_id = svc.resolve_party(db, customer_id=body.customer_id, buyer_id=body.buyer_id,
                                                          buyer_name=body.buyer_name, required=False)
    svc.audit(db, user.username, "MATERIAL_ASSIGNMENT_UPDATED", "material_assignment", row.id, {"ad_account_id": row.ad_account_id, "fields": sorted(data), "changes": changes})
    db.commit()
    return _assignments_out(db, [row])[0]


# ------------------------------------------------------------------ sales
class SaleBody(BaseModel):
    sale_date: date
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)
    buyer_name: Optional[str] = None
    item_type: Literal["TKQC", "VIA", "PAGE", "OTHER"]
    quantity: int = Field(..., gt=0, lt=1_000_000)
    unit_price_usd: Decimal = Field(..., gt=0)
    payment_status: Literal["PAID", "UNPAID"] = "UNPAID"
    note: Optional[str] = None


class SalePatch(BaseModel):
    sale_date: Optional[date] = None
    customer_id: Optional[int] = Field(None, ge=1)
    buyer_id: Optional[int] = Field(None, ge=1)
    buyer_name: Optional[str] = None
    item_type: Optional[Literal["TKQC", "VIA", "PAGE", "OTHER"]] = None
    quantity: Optional[int] = Field(None, gt=0, lt=1_000_000)
    unit_price_usd: Optional[Decimal] = Field(None, gt=0)
    payment_status: Optional[Literal["PAID", "UNPAID"]] = None
    note: Optional[str] = None


def _sale_out(s: MaterialSale, labels: dict[str, str]) -> dict[str, Any]:
    return {"id": s.id, "sale_date": s.sale_date.isoformat(), "month_key": s.month_key, "customer_id": s.customer_id, "buyer_id": s.buyer_id,
            "buyer_label": labels.get(svc.buyer_key(s.customer_id, s.buyer_id) or ""), "kind": "CRM" if s.customer_id else "RETAIL",
            "item_type": s.item_type, "quantity": s.quantity, "unit_price_usd": svc.usd_str(s.unit_price_usd), "total_usd": svc.usd_str(s.total_usd),
            "payment_status": s.payment_status, "note": s.note, "created_by": s.created_by}


def _sale_snapshot(s: MaterialSale) -> dict[str, Any]:
    return {k: v for k, v in _sale_out(s, {}).items() if k != "buyer_label"}


@router.get("/sales")
def list_sales(month: Optional[str] = None, payment_status: Optional[Literal["PAID", "UNPAID"]] = None, kind: Kind = "ALL",
               customer_id: Optional[int] = None, buyer_id: Optional[int] = None, limit: int = Query(1000, ge=1, le=5000),
               db: Session = Depends(get_db), user: StaffUser = Staff) -> list[dict[str, Any]]:
    stmt = _kind_filter(_scoped(select(MaterialSale), MaterialSale, _scope_ids(db, user)), MaterialSale, kind)
    key = svc.check_month(month)
    if key:
        stmt = stmt.where(MaterialSale.month_key == key)
    if payment_status:
        stmt = stmt.where(MaterialSale.payment_status == payment_status)
    if customer_id:
        stmt = stmt.where(MaterialSale.customer_id == customer_id)
    if buyer_id:
        stmt = stmt.where(MaterialSale.buyer_id == buyer_id)
    rows = db.scalars(stmt.order_by(MaterialSale.sale_date.desc(), MaterialSale.id.desc()).limit(limit)).all()
    labels = svc.buyer_labels(db, rows)
    return [_sale_out(s, labels) for s in rows]


@router.post("/sales", status_code=201)
def create_sale(body: SaleBody, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    _check_party_scope(body.customer_id, _scope_ids(db, user))
    cid, bid = svc.resolve_party(db, customer_id=body.customer_id, buyer_id=body.buyer_id, buyer_name=body.buyer_name)
    price = svc.positive(body.unit_price_usd, "Đơn giá", places=4)
    sale = MaterialSale(sale_date=body.sale_date, month_key=svc.month_key(body.sale_date), customer_id=cid, buyer_id=bid,
                        item_type=body.item_type, quantity=body.quantity, unit_price_usd=price,
                        total_usd=svc.sale_total(body.quantity, price), payment_status=body.payment_status, note=body.note,
                        created_by=user.username)
    db.add(sale)
    db.flush()
    svc.audit(db, user.username, "MATERIAL_SALE_CREATED", "material_sale", sale.id, _sale_snapshot(sale))
    db.commit()
    return _sale_out(sale, svc.buyer_labels(db, [sale]))


@router.patch("/sales/{sale_id}")
def patch_sale(sale_id: int, body: SalePatch, db: Session = Depends(get_db), user: StaffUser = Staff) -> dict[str, Any]:
    ids = _scope_ids(db, user)
    sale = _owned(db, MaterialSale, sale_id, ids)
    data = body.model_dump(exclude_unset=True)
    before = _sale_snapshot(sale)
    _check_party_scope(body.customer_id, ids)
    if {"customer_id", "buyer_id", "buyer_name"} & set(data):
        sale.customer_id, sale.buyer_id = svc.resolve_party(db, customer_id=body.customer_id, buyer_id=body.buyer_id, buyer_name=body.buyer_name)
    for field in ("item_type", "quantity", "payment_status", "note"):
        if field in data and data[field] is not None:
            setattr(sale, field, data[field])
    if body.sale_date is not None:
        sale.sale_date, sale.month_key = body.sale_date, svc.month_key(body.sale_date)
    if body.unit_price_usd is not None:
        sale.unit_price_usd = svc.positive(body.unit_price_usd, "Đơn giá", places=4)
    sale.total_usd = svc.sale_total(sale.quantity, sale.unit_price_usd)
    svc.audit(db, user.username, "MATERIAL_SALE_UPDATED", "material_sale", sale.id, {"before": before, "after": _sale_snapshot(sale)})
    db.commit()
    return _sale_out(sale, svc.buyer_labels(db, [sale]))


@router.delete("/sales/{sale_id}")
def delete_sale(sale_id: int, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    sale = db.get(MaterialSale, sale_id)
    if sale is None:
        raise HTTPException(404, "Không tìm thấy đơn bán.")
    svc.audit(db, user.username, "MATERIAL_SALE_DELETED", "material_sale", sale.id, _sale_snapshot(sale))  # giữ bản chụp để truy vết
    db.delete(sale)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ purchases (giá nhập: chỉ Admin)
class PurchaseBody(BaseModel):
    purchase_date: date
    item_category: str = Field(..., min_length=1, max_length=64)
    unit_price_vnd: Decimal = Field(..., gt=0)
    quantity: int = Field(..., gt=0, lt=1_000_000)
    payment_status: Literal["PAID", "UNPAID"] = "PAID"
    note: Optional[str] = None


class PurchasePatch(BaseModel):
    purchase_date: Optional[date] = None
    item_category: Optional[str] = Field(None, min_length=1, max_length=64)
    unit_price_vnd: Optional[Decimal] = Field(None, gt=0)
    quantity: Optional[int] = Field(None, gt=0, lt=1_000_000)
    payment_status: Optional[Literal["PAID", "UNPAID"]] = None
    note: Optional[str] = None


def _purchase_out(p: MaterialPurchase) -> dict[str, Any]:
    return {"id": p.id, "purchase_date": p.purchase_date.isoformat(), "month_key": p.month_key, "item_category": p.item_category,
            "unit_price_vnd": svc.plain(p.unit_price_vnd), "quantity": p.quantity, "total_vnd": svc.plain(svc.q_vnd(p.total_vnd)),
            "payment_status": p.payment_status, "note": p.note, "created_by": p.created_by}


@router.get("/purchases")
def list_purchases(month: Optional[str] = None, payment_status: Optional[Literal["PAID", "UNPAID"]] = None,
                   limit: int = Query(1000, ge=1, le=5000), db: Session = Depends(get_db), user: StaffUser = Admin) -> list[dict[str, Any]]:
    stmt = select(MaterialPurchase)
    key = svc.check_month(month)
    if key:
        stmt = stmt.where(MaterialPurchase.month_key == key)
    if payment_status:
        stmt = stmt.where(MaterialPurchase.payment_status == payment_status)
    return [_purchase_out(p) for p in db.scalars(stmt.order_by(MaterialPurchase.purchase_date.desc(), MaterialPurchase.id.desc()).limit(limit))]


@router.post("/purchases", status_code=201)
def create_purchase(body: PurchaseBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    price = svc.positive(body.unit_price_vnd, "Đơn giá nhập", places=2)
    row = MaterialPurchase(purchase_date=body.purchase_date, month_key=svc.month_key(body.purchase_date), item_category=body.item_category.strip(),
                           unit_price_vnd=price, quantity=body.quantity, total_vnd=svc.purchase_total(body.quantity, price),
                           payment_status=body.payment_status, note=body.note, created_by=user.username)
    db.add(row)
    db.flush()
    svc.audit(db, user.username, "MATERIAL_PURCHASE_CREATED", "material_purchase", row.id, _purchase_out(row))
    db.commit()
    return _purchase_out(row)


@router.patch("/purchases/{row_id}")
def patch_purchase(row_id: int, body: PurchasePatch, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    row = db.get(MaterialPurchase, row_id)
    if row is None:
        raise HTTPException(404, "Không tìm thấy dòng nhập hàng.")
    before = _purchase_out(row)
    data = body.model_dump(exclude_unset=True)
    for field in ("item_category", "quantity", "payment_status", "note"):
        if field in data and data[field] is not None:
            setattr(row, field, data[field].strip() if field == "item_category" else data[field])
    if body.purchase_date is not None:
        row.purchase_date, row.month_key = body.purchase_date, svc.month_key(body.purchase_date)
    if body.unit_price_vnd is not None:
        row.unit_price_vnd = svc.positive(body.unit_price_vnd, "Đơn giá nhập", places=2)
    row.total_vnd = svc.purchase_total(row.quantity, row.unit_price_vnd)
    svc.audit(db, user.username, "MATERIAL_PURCHASE_UPDATED", "material_purchase", row.id, {"before": before, "after": _purchase_out(row)})
    db.commit()
    return _purchase_out(row)


@router.delete("/purchases/{row_id}")
def delete_purchase(row_id: int, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    row = db.get(MaterialPurchase, row_id)
    if row is None:
        raise HTTPException(404, "Không tìm thấy dòng nhập hàng.")
    svc.audit(db, user.username, "MATERIAL_PURCHASE_DELETED", "material_purchase", row.id, _purchase_out(row))
    db.delete(row)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ fund entries (vốn quỹ: chỉ Admin)
class FundBody(BaseModel):
    entry_date: date
    amount_vnd: Decimal = Field(..., gt=0)
    status: Literal["DONE", "PENDING"] = "DONE"
    note: Optional[str] = None


class FundPatch(BaseModel):
    entry_date: Optional[date] = None
    amount_vnd: Optional[Decimal] = Field(None, gt=0)
    status: Optional[Literal["DONE", "PENDING"]] = None
    note: Optional[str] = None


def _fund_out(f: MaterialFundEntry) -> dict[str, Any]:
    return {"id": f.id, "entry_date": f.entry_date.isoformat(), "month_key": f.month_key, "amount_vnd": svc.plain(svc.q_vnd(f.amount_vnd)),
            "status": f.status, "note": f.note, "created_by": f.created_by}


@router.get("/fund-entries")
def list_fund(month: Optional[str] = None, limit: int = Query(1000, ge=1, le=5000), db: Session = Depends(get_db),
              user: StaffUser = Admin) -> list[dict[str, Any]]:
    stmt = select(MaterialFundEntry)
    key = svc.check_month(month)
    if key:
        stmt = stmt.where(MaterialFundEntry.month_key == key)
    return [_fund_out(f) for f in db.scalars(stmt.order_by(MaterialFundEntry.entry_date.desc(), MaterialFundEntry.id.desc()).limit(limit))]


@router.post("/fund-entries", status_code=201)
def create_fund(body: FundBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    row = MaterialFundEntry(entry_date=body.entry_date, month_key=svc.month_key(body.entry_date),
                            amount_vnd=svc.positive(body.amount_vnd, "Số tiền", places=0), status=body.status, note=body.note,
                            created_by=user.username)
    db.add(row)
    db.flush()
    svc.audit(db, user.username, "MATERIAL_FUND_CREATED", "material_fund", row.id, _fund_out(row))
    db.commit()
    return _fund_out(row)


@router.patch("/fund-entries/{row_id}")
def patch_fund(row_id: int, body: FundPatch, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    row = db.get(MaterialFundEntry, row_id)
    if row is None:
        raise HTTPException(404, "Không tìm thấy dòng vốn quỹ.")
    before = _fund_out(row)
    if body.entry_date is not None:
        row.entry_date, row.month_key = body.entry_date, svc.month_key(body.entry_date)
    if body.amount_vnd is not None:
        row.amount_vnd = svc.positive(body.amount_vnd, "Số tiền", places=0)
    for field in ("status", "note"):
        if field in body.model_fields_set and getattr(body, field) is not None:
            setattr(row, field, getattr(body, field))
    svc.audit(db, user.username, "MATERIAL_FUND_UPDATED", "material_fund", row.id, {"before": before, "after": _fund_out(row)})
    db.commit()
    return _fund_out(row)


@router.delete("/fund-entries/{row_id}")
def delete_fund(row_id: int, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    row = db.get(MaterialFundEntry, row_id)
    if row is None:
        raise HTTPException(404, "Không tìm thấy dòng vốn quỹ.")
    svc.audit(db, user.username, "MATERIAL_FUND_DELETED", "material_fund", row.id, _fund_out(row))
    db.delete(row)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ import từ Google Sheet (chỉ đọc nguồn)
class ImportPreviewBody(BaseModel):
    spreadsheet_url: Optional[str] = None
    spreadsheet_id: Optional[str] = None
    default_year: Optional[int] = Field(None, ge=2000, le=2100)


class BuyerMapping(BaseModel):
    name: str
    action: Literal["CRM", "RETAIL", "IGNORE"]
    customer_id: Optional[int] = Field(None, ge=1)


class ImportConfirmBody(ImportPreviewBody):
    mappings: list[BuyerMapping]


def _year(body: ImportPreviewBody) -> int:
    return body.default_year or datetime.now(svc_tz()).year


def svc_tz():
    from zoneinfo import ZoneInfo
    return ZoneInfo("Asia/Ho_Chi_Minh")


def _wrap_sheet_errors(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    from app.connectors.sheets import SheetsAPIError
    try:
        return call()
    except SheetsAPIError as exc:
        status = getattr(exc, "status_code", None)
        if status == 403:
            raise HTTPException(502, "Google từ chối đọc Sheet (403). Chia sẻ Sheet cho email Service Account với quyền xem.") from None
        raise HTTPException(502, f"Không đọc được Google Sheet: {exc}") from None


@router.post("/import/preview")
def import_preview(body: ImportPreviewBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    result = _wrap_sheet_errors(lambda: importer.preview(db, body.spreadsheet_url or body.spreadsheet_id, _year(body)))
    svc.audit(db, user.username, "MATERIAL_IMPORT_PREVIEWED", "material_import", result.get("spreadsheet_id", ""), {"totals": result.get("totals")})
    db.commit()
    return result


@router.post("/import/confirm")
def import_confirm(body: ImportConfirmBody, db: Session = Depends(get_db), user: StaffUser = Admin) -> dict[str, Any]:
    maps = [m.model_dump() for m in body.mappings]
    try:
        result = _wrap_sheet_errors(lambda: importer.confirm(db, body.spreadsheet_url or body.spreadsheet_id, _year(body), maps, actor=user.username))
    except Exception:
        db.rollback()
        raise
    db.commit()
    return result


# ------------------------------------------------------------------ Nhật ký hoạt động (chỉ OWNER/ADMIN, chỉ đọc)
SENSITIVE_KEYS = {"fb_password", "two_fa", "email_password", "cookie", "token", "password", "secret", "access_token", "fb_dtsg"}


def _redact(value: Any) -> Any:
    """Phòng thủ: dù log đã không chứa bí mật, vẫn che mọi khóa nhạy cảm trước khi trả ra."""
    if isinstance(value, dict):
        return {k: ("***" if str(k).lower() in SENSITIVE_KEYS else _redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _vn_day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


@router.get("/audit-logs")
def list_audit_logs(actor: Optional[str] = None, action: Optional[str] = None, from_date: Optional[date] = None, to_date: Optional[date] = None,
                    q: Optional[str] = Query(None, max_length=100), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50),
                    db: Session = Depends(get_db), user: StaffUser = AdminOnly) -> dict[str, Any]:
    """Chỉ log của module /materials (action bắt đầu bằng MATERIAL_). Chỉ đọc: không có endpoint sửa/xoá nhật ký."""
    base = select(AuditLog).where(AuditLog.action.like("MATERIAL\\_%", escape="\\"))
    stmt = base
    if actor:
        stmt = stmt.where(AuditLog.actor == actor)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if from_date:
        stmt = stmt.where(AuditLog.created_at >= _vn_day_start(from_date))
    if to_date:
        stmt = stmt.where(AuditLog.created_at < _vn_day_start(to_date) + timedelta(days=1))
    if q and q.strip():
        needle = q.strip().lower()
        like = f"%{needle}%"
        escaped = f"%{json.dumps(needle)[1:-1]}%"  # JSON lưu dạng \\uXXXX cho ký tự có dấu
        detail = func.lower(cast(AuditLog.detail, Text))
        stmt = stmt.where(or_(func.lower(AuditLog.actor).like(like), func.lower(AuditLog.action).like(like),
                              func.lower(AuditLog.entity_id).like(like), detail.like(like), detail.like(escaped)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    actors = [a for a in db.scalars(select(AuditLog.actor).where(AuditLog.id.in_(select(base.with_only_columns(AuditLog.id).subquery().c.id))).distinct().order_by(AuditLog.actor))]
    actions = [a for a in db.scalars(select(AuditLog.action).where(AuditLog.action.like("MATERIAL\\_%", escape="\\")).distinct().order_by(AuditLog.action))]
    return {"items": [{"id": r.id, "created_at": (r.created_at.replace(tzinfo=ZoneInfo("UTC")) if r.created_at.tzinfo is None else r.created_at).isoformat(),
                       "actor": r.actor, "action": r.action, "entity_type": r.entity_type, "entity_id": r.entity_id,
                       "detail": _redact(r.detail)} for r in rows],
            "total": total, "page": page, "page_size": page_size, "actors": actors, "actions": actions}
