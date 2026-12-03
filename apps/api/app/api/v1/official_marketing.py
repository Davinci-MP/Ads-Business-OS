"""Official Marketing API workflows; CRM templates reuse saved_ad_assets."""
from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.api.v1.meta_review import (DB, Via, Identifier, Name, Task, CreateCampaign, Confirmed,
    AccountChange, review_http_client, verified_account, authorize_write, money)
from app.connectors.meta import MetaAPIError
from app.connectors.meta_review import MetaReviewConnector
from app.core.security import get_current_staff, log_staff_action
from app.models.staff import StaffUser
from app.models.via import ViaProfile
from app.models.extension_remote import SavedAdAsset
from app.services.meta_review import review_token, record_call

router = APIRouter(prefix="/adscheck", tags=["official-marketing"])
Staff = Annotated[StaffUser, Depends(get_current_staff)]


def operator(staff: Staff) -> StaffUser:
    if staff.role not in {"OWNER", "ADMIN", "STAFF_OPS"}:
        raise HTTPException(403, "Chỉ quản trị hoặc nhân viên vận hành được quản lý tài sản Meta.")
    return staff


Operator = Annotated[StaffUser, Depends(operator)]


def connector(via_id: Via, db: DB, staff: Operator,
              client: Annotated[httpx.Client, Depends(review_http_client)]) -> Iterator[MetaReviewConnector]:
    via = db.get(ViaProfile, via_id)
    token = review_token(db, via_id) if via else None
    if not token and via and via.token_status == "ACTIVE":
        token = via.access_token
    if not token:
        raise HTTPException(409, "VIA chưa có token Meta hợp lệ. Cấp quyền trong Dàn VIA.")
    try:
        yield MetaReviewConnector(token, client, lambda op, ok, status, code: record_call(db, staff, op, ok, status, code))
    except MetaAPIError as exc:
        raise HTTPException(502, f"Meta từ chối thao tác (mã {exc.error_code or exc.status_code or 'không rõ'}).") from exc


Official = Annotated[MetaReviewConnector, Depends(connector)]


class Share(BaseModel):
    account_id: Identifier
    bm_id: Identifier
    tasks: list[Task] = Field(min_length=1, max_length=3)
    confirm: Literal[True]


class Assignment(Share):
    user_id: Identifier


@router.post("/accounts/share-bm")
def share(payload: Share, graph: Official, db: DB, staff: Operator) -> dict:
    authorize_write(db, staff, "share-bm", payload.account_id, payload.bm_id,
                    target_ids=[payload.account_id, payload.bm_id])
    verified_account(graph, payload.account_id, {"MANAGE"})
    return graph.share_business(payload.account_id, payload.bm_id, list(dict.fromkeys(payload.tasks)))


@router.get("/businesses/{business}/users")
def members(business: Identifier, graph: Official, after: str | None = None) -> dict:
    return graph.list("members", business, after=after)


@router.post("/accounts/assign-bm-user")
def assign(payload: Assignment, graph: Official, db: DB, staff: Operator) -> dict:
    authorize_write(db, staff, "assign-user", payload.account_id, payload.user_id,
                    target_ids=[payload.account_id, payload.bm_id])
    info = verified_account(graph, payload.account_id, {"MANAGE"})
    if str((info.get("business") or {}).get("id")) != payload.bm_id:
        raise HTTPException(409, "BM không sở hữu TKQC đã chọn.")
    after = None
    for _ in range(100):
        page = graph.list("members", payload.bm_id, after=after)
        if any(str(row.get("id")) == payload.user_id for row in page["items"]):
            return graph.assign_user(payload.account_id, payload.user_id, list(dict.fromkeys(payload.tasks)))
        after = page["next"]
        if not after:
            break
    raise HTTPException(409, "Người dùng không nằm trong danh sách thành viên BM.")


@router.post("/accounts/{account}/settings")
def account_settings(account: Identifier, payload: AccountChange, graph: Official, db: DB, staff: Operator) -> dict:
    authorize_write(db, staff, "update-account", account)
    info = verified_account(graph, account, {"MANAGE"})
    fields = {"name": payload.name} if payload.name is not None else {}
    if payload.spend_cap is not None:
        fields["spend_cap"] = money(payload.spend_cap, info, minor_units=False)
    return graph.request("update-account", f"act_{account}", method="POST", fields=fields, shape="write")


@router.get("/accounts/{account}/saved-audiences")
def audiences(account: Identifier, graph: Official, after: str | None = None) -> dict:
    verified_account(graph, account, {"MANAGE", "ADVERTISE", "ANALYZE", "AA_ANALYZE"})
    return graph.list("saved-audiences", account, after=after)


@router.post("/accounts/{account}/saved-audiences")
def unsupported_audience_create(account: Identifier, staff: Operator) -> None:
    raise HTTPException(405, "Meta không hỗ trợ POST saved_audiences. Lưu mẫu đối tượng CRM tại /audience-templates.")


class AudienceTemplate(BaseModel):
    name: Name
    targeting: dict[str, Any]


class DraftTemplate(BaseModel):
    campaign: CreateCampaign
    draft: dict[str, Any]
    adsets: list[dict[str, Any]] = Field(default_factory=list, max_length=100)

    @staticmethod
    def validate_adsets(adsets):
        allowed = {"name", "optimization_goal", "billing_event", "targeting", "start_time", "end_time",
                   "destination_type", "promoted_object", "attribution_spec", "frequency_control_specs"}
        for adset in adsets:
            if set(adset) - allowed or not all(adset.get(k) for k in ("name", "optimization_goal", "billing_event", "targeting")):
                raise HTTPException(422, "Nhóm quảng cáo có cấu hình không được hỗ trợ. Dùng ngân sách chiến dịch ngày và giá thầu chi phí thấp nhất.")


def store(db, staff, account, kind, name, payload):
    if len(json.dumps(payload, ensure_ascii=False)) > 500_000:
        raise HTTPException(422, "Bản nháp quá lớn. Không lưu ảnh/video dạng dữ liệu nhúng.")
    row = SavedAdAsset(asset_type=kind, name=name, source_account_id=account, payload=payload)
    db.add(row)
    log_staff_action(db, staff, "SAVE_AD_TEMPLATE", target_account_ids=[account], detail=kind)
    db.commit()
    return {"id": row.id, "name": row.name, "payload": row.payload}


@router.get("/accounts/{account}/templates")
def templates(account: Identifier, db: DB, staff: Operator) -> dict:
    rows = db.scalars(select(SavedAdAsset).where(SavedAdAsset.source_account_id == account,
        SavedAdAsset.asset_type.in_(["OFFICIAL_AUDIENCE", "OFFICIAL_CAMPAIGN_DRAFT"])).order_by(SavedAdAsset.id.desc())).all()
    return {"items": [{"id": r.id, "name": r.name, "kind": r.asset_type, "payload": r.payload} for r in rows]}


@router.post("/accounts/{account}/audience-templates")
def save_audience(account: Identifier, payload: AudienceTemplate, db: DB, staff: Operator) -> dict:
    return store(db, staff, account, "OFFICIAL_AUDIENCE", payload.name, payload.model_dump())


@router.post("/accounts/{account}/drafts")
def save_draft(account: Identifier, payload: DraftTemplate, db: DB, staff: Operator) -> dict:
    payload.validate_adsets(payload.adsets)
    return store(db, staff, account, "OFFICIAL_CAMPAIGN_DRAFT", payload.campaign.name,
                 {**payload.model_dump(mode="json"), "status": "DRAFT"})


@router.post("/accounts/{account}/drafts/{draft_id}/publish")
def publish(account: Identifier, draft_id: int, payload: Confirmed, graph: Official, db: DB, staff: Operator) -> dict:
    row = db.get(SavedAdAsset, draft_id)
    if not row or row.asset_type != "OFFICIAL_CAMPAIGN_DRAFT" or row.source_account_id != account:
        raise HTTPException(404, "Không tìm thấy bản nháp của TKQC.")
    if row.payload.get("status") != "DRAFT":
        raise HTTPException(409, "Bản nháp đã gửi hoặc đang chờ đối chiếu Meta. Không gửi lại.")
    campaign = CreateCampaign.model_validate(row.payload["campaign"])
    DraftTemplate.validate_adsets(row.payload.get("adsets", []))
    authorize_write(db, staff, "create-campaign", account)
    info = verified_account(graph, account, {"MANAGE", "ADVERTISE"})
    budget = money(campaign.daily_budget, info, minor_units=True)
    previous = row.payload
    claimed = db.execute(update(SavedAdAsset).where(SavedAdAsset.id == draft_id,
        SavedAdAsset.payload["status"].as_string() == "DRAFT").values(payload={**previous, "status": "PUBLISHING"}))
    db.commit()
    if claimed.rowcount != 1:
        raise HTTPException(409, "Bản nháp đang được xử lý.")
    result = graph.create_campaign(account, campaign.name, campaign.objective,
        campaign.special_ad_categories, campaign.special_ad_category_country, budget)
    row.payload = {**previous, "status": "PUBLISHING", "meta_campaign_id": result["id"], "meta_adset_ids": []}
    db.commit()
    for adset in previous.get("adsets", []):
        fields = {key: json.dumps(value) if isinstance(value, (dict, list)) else value for key, value in adset.items()}
        created = graph.request("create-adset", f"act_{account}/adsets", method="POST", shape="created",
                                fields={**fields, "campaign_id": result["id"], "status": "PAUSED"})
        row.payload = {**row.payload, "meta_adset_ids": [*row.payload["meta_adset_ids"], created["id"]]}
        db.commit()
    row.payload = {**row.payload, "status": "PAUSED"}
    db.commit()
    return {"id": result["id"], "status": "PAUSED", "draft_id": draft_id}
