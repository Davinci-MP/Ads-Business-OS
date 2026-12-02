"""Owner-only Meta Graph v26.0 screens. These calls do not alter reconciled data."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.orm import Session

from app.connectors.meta import MetaAPIError
from app.connectors.meta_review import ACCOUNT_FIELDS, MetaReviewConnector, graph_money
from app.core.config import settings
from app.core.security import log_staff_action, require_owner
from app.db import get_db
from app.models.staff import StaffUser
from app.models.via import ViaProfile
from app.services.meta_review import record_call, review_health, review_token

router = APIRouter(prefix="/meta-review", tags=["meta-review"])
Owner = Annotated[StaffUser, Depends(require_owner)]
DB = Annotated[Session, Depends(get_db)]
Asset = Annotated[str, Path(pattern=r"^[0-9]{1,32}$")]
Via = Annotated[int, Query(gt=0)]
Cursor = Annotated[str | None, Query(max_length=2048)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,32}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Amount = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=4)]
Task = Literal["MANAGE", "ADVERTISE", "ANALYZE"]
CampaignStatus = Literal["PAUSED", "ACTIVE"]
Category = Literal["CREDIT", "EMPLOYMENT", "HOUSING", "ISSUES_ELECTIONS_POLITICS", "FINANCIAL_PRODUCTS_SERVICES"]
Country = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
Objective = Literal["OUTCOME_AWARENESS", "OUTCOME_TRAFFIC", "OUTCOME_ENGAGEMENT", "OUTCOME_LEADS", "OUTCOME_APP_PROMOTION", "OUTCOME_SALES"]


def writes_enabled() -> bool:
    return settings.app_env in {"local", "production"} and settings.meta_writes_enabled


def review_http_client() -> Iterator[httpx.Client]:
    with httpx.Client(timeout=20) as client:
        yield client


def review_connector(via_id: Via, staff: Owner, db: DB,
                     client: Annotated[httpx.Client, Depends(review_http_client)]) -> Iterator[MetaReviewConnector]:
    token = review_token(db, via_id) if db.get(ViaProfile, via_id) else None
    if not token:
        raise HTTPException(409, "Cần cấp quyền Meta App Review cho hồ sơ này.")
    try:
        yield MetaReviewConnector(token, client, lambda op, ok, status, code: record_call(db, staff, op, ok, status, code))
    except MetaAPIError as exc:
        if exc.error_code in {10, 190, 200, 283} or exc.status_code in {401, 403}:
            raise HTTPException(403, "Meta từ chối quyền hoặc phiên OAuth đã hết hạn.") from exc
        if exc.error_code in {4, 17, 32, 613, 80004, 80009} or exc.status_code == 429:
            raise HTTPException(429, "Meta đang giới hạn tần suất. Vui lòng thử lại sau.") from exc
        detail = f"Meta không xác nhận yêu cầu (mã {exc.error_code})." if exc.error_code is not None else str(exc)
        raise HTTPException(502, detail) from exc


Graph = Annotated[MetaReviewConnector, Depends(review_connector)]


class Confirmed(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: Literal[True]


class CreateCampaign(Confirmed):
    name: Name
    objective: Objective
    daily_budget: Annotated[Amount, Field(gt=0)]
    special_ad_categories: list[Category] = Field(max_length=5)
    special_ad_category_country: list[Country] = Field(default_factory=list, max_length=50)


class CampaignChange(Confirmed):
    status: CampaignStatus | None = None
    daily_budget: Annotated[Amount, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.status is None and self.daily_budget is None:
            raise ValueError("Chọn ít nhất một thay đổi chiến dịch.")
        return self


class AccountChange(Confirmed):
    name: Name | None = None
    spend_cap: Amount | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.name is None and self.spend_cap is None:
            raise ValueError("Chọn ít nhất một thay đổi tài khoản.")
        return self


class AssignUser(Confirmed):
    user_id: Identifier
    tasks: list[Task] = Field(min_length=1, max_length=3)


def verified_account(graph: MetaReviewConnector, account: str, tasks: set[str]) -> dict:
    value = graph.request("account", f"act_{account}", fields={"fields": ACCOUNT_FIELDS}, shape="created")
    if value.get("account_status") not in (1, "1") or not tasks.intersection(value.get("user_tasks") or []):
        raise HTTPException(409, "Bỏ qua TKQC không hoạt động hoặc chưa xác nhận đủ quyền.")
    return value


def authorize_write(db: Session, staff: StaffUser, action: str, account: str, target: str | None = None) -> None:
    if not writes_enabled():
        raise HTTPException(403, "Ghi Meta đang bị khóa theo cấu hình máy chủ hoặc môi trường chỉ đọc.")
    log_staff_action(db, staff, "META_REVIEW_WRITE", target_account_ids=[account],
                     status_value="APPROVED", detail=f"{action}" + (f":{target}" if target else ""))
    db.commit()


def money(amount: Decimal, account: dict, *, minor_units: bool) -> str:
    try:
        return graph_money(amount, account.get("currency", ""), minor_units=minor_units)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/health")
def health(staff: Owner, db: DB) -> dict:
    return {**review_health(db), "writes_enabled": writes_enabled()}


class TierRun(BaseModel):
    calls: int = Field(default=520, ge=1, le=2000)
    delay_seconds: int = Field(default=3, ge=2, le=60)


@router.get("/access-tier")
def access_tier_status(staff: Owner, db: DB) -> dict:
    from app.services.meta_access_tier import status
    return status(db)


@router.post("/access-tier/start")
def access_tier_start(payload: TierRun, background: BackgroundTasks, staff: Owner, db: DB) -> dict:
    from app.services.meta_access_tier import start, run
    try:
        state = start(db, staff.id, payload.calls, payload.delay_seconds)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    background.add_task(run, state["run_id"])
    return state


@router.post("/access-tier/stop")
def access_tier_stop(staff: Owner, db: DB) -> dict:
    from app.services.meta_access_tier import stop
    return stop(db)


@router.get("/connection")
def connection(via_id: Via, staff: Owner, db: DB) -> dict:
    return {"connected": bool(db.get(ViaProfile, via_id) and review_token(db, via_id))}


@router.get("/profile")
def profile(graph: Graph) -> dict:
    result = graph.request("profile", "me", fields={"fields": "id,name,email,picture"}, shape="created")
    return {key: result[key] for key in ("id", "name", "email", "picture") if key in result}


@router.get("/assets/{kind}")
def assets(kind: Literal["accounts", "businesses", "pages"], graph: Graph, after: Cursor = None) -> dict:
    return graph.list(kind, after=after)


@router.get("/accounts/{account}/{kind}")
def account_data(account: Asset, kind: Literal["campaigns", "adsets", "insights", "assigned-users"], graph: Graph, after: Cursor = None) -> dict:
    info = verified_account(graph, account, {"MANAGE", "ADVERTISE", "ANALYZE", "AA_ANALYZE"})
    if kind == "assigned-users":
        business_id = (info.get("business") or {}).get("id")
        if not business_id:
            raise HTTPException(409, "TKQC chưa thuộc Business Manager.")
        params = {"fields": "id,name,tasks", "business": business_id, "limit": "25"}
        if after:
            params["after"] = after
        raw = graph.request(kind, f"act_{account}/assigned_users", fields=params, shape="list")
        return graph.page(raw)
    return graph.list(kind, account, after=after)


@router.get("/businesses/{business}/{kind}")
def business_data(business: Asset, kind: Literal["owned-accounts", "members", "catalogs"], graph: Graph, after: Cursor = None) -> dict:
    return graph.list(kind, business, after=after)


@router.get("/catalogs/{catalog}/products")
def products(catalog: Asset, graph: Graph, after: Cursor = None) -> dict:
    return graph.list("products", catalog, after=after)


@router.get("/pages/{page}/instagram")
def instagram(page: Asset, graph: Graph) -> dict:
    result = graph.request("instagram", page, fields={"fields": "id,instagram_business_account{id,username,name,followers_count}"}, shape="created")
    return {"account": result.get("instagram_business_account")}


@router.get("/pages/{page}/posts")
def posts(page: Asset, graph: Graph, after: Cursor = None) -> dict:
    return graph.list("posts", page, after=after)


@router.post("/accounts/{account}/campaigns")
def create_campaign(account: Asset, payload: CreateCampaign, graph: Graph, db: DB, staff: Owner) -> dict:
    authorize_write(db, staff, "create-campaign", account)
    info = verified_account(graph, account, {"MANAGE", "ADVERTISE"})
    return graph.create_campaign(account, payload.name, payload.objective, payload.special_ad_categories,
                                 payload.special_ad_category_country, money(payload.daily_budget, info, minor_units=True))


@router.post("/accounts/{account}/campaigns/{campaign}")
def update_campaign(account: Asset, campaign: Asset, payload: CampaignChange, graph: Graph, db: DB, staff: Owner) -> dict:
    authorize_write(db, staff, "update-campaign", account, campaign)
    info = verified_account(graph, account, {"MANAGE", "ADVERTISE"})
    campaign_info = graph.request("campaign", campaign, fields={"fields": "id,account_id"}, shape="created")
    if str(campaign_info.get("account_id", "")) != account:
        raise HTTPException(409, "Chiến dịch không thuộc TKQC đang chọn.")
    fields = {}
    if payload.status:
        fields["status"] = payload.status
    if payload.daily_budget is not None:
        fields["daily_budget"] = money(payload.daily_budget, info, minor_units=True)
    return graph.request("update-campaign", campaign, method="POST", fields=fields, shape="write")


@router.post("/accounts/{account}")
def update_account(account: Asset, payload: AccountChange, graph: Graph, db: DB, staff: Owner) -> dict:
    authorize_write(db, staff, "update-account", account)
    info = verified_account(graph, account, {"MANAGE"})
    fields = {}
    if payload.name is not None:
        fields["name"] = payload.name
    if payload.spend_cap is not None:
        fields["spend_cap"] = money(payload.spend_cap, info, minor_units=False)
    return graph.request("update-account", f"act_{account}", method="POST", fields=fields, shape="write")


@router.post("/accounts/{account}/assigned-users")
def assign_user(account: Asset, payload: AssignUser, graph: Graph, db: DB, staff: Owner) -> dict:
    authorize_write(db, staff, "assign-user", account, payload.user_id)
    verified_account(graph, account, {"MANAGE"})
    return graph.assign_user(account, payload.user_id, list(dict.fromkeys(payload.tasks)))


@router.delete("/accounts/{account}/assigned-users/{user}")
def remove_user(account: Asset, user: Asset, graph: Graph, db: DB, staff: Owner,
                confirm: Annotated[Literal["true"], Query()]) -> dict:
    authorize_write(db, staff, "remove-user", account, user)
    verified_account(graph, account, {"MANAGE"})
    return graph.assign_user(account, user, None)
