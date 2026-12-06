"""API Ads Check Pro — 4 Trụ Cột: Vận Hành Tác Vụ, Super Target, Ads Save & Bulk Camp (D-065)."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.meta_proof import with_appsecret_proof
from app.core.local_admin import (
    require_adscheck_read_access,
    require_bridge_token,
    require_local_admin_or_owner,
)
from app.core.security import get_current_staff, log_staff_action
from app.db import get_db
from app.models.customer import Customer
from app.models.extension_remote import (
    RemoteViaCommand,
    SavedAdAsset,
    WorkflowTemplate,
)
from app.models.staff import StaffUser
from app.models.via import SyncedAdAccount, SyncedBM, ViaProfile
from app.services.via_manager import serialize_synced_ad_account
from app.services.app_settings import get_customer_fee_for_month
from app.services.workflow_presets import BUILTIN_WORKFLOW_PRESETS, seed_workflow_presets

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/ads-check",
    tags=["ads-check-4pillars"],
    dependencies=[Depends(require_local_admin_or_owner)],
)


# ==============================================================================
# PYDANTIC SCHEMAS
# ==============================================================================

class WorkflowCreateRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=2, max_length=255)
    category: str = Field(..., min_length=2, max_length=64)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    jitter_min_ms: int = Field(1000, ge=100, le=10000)
    jitter_max_ms: int = Field(3000, ge=500, le=30000)


class SavedAssetCreateRequest(BaseModel):
    # AUDIENCE, AD_POST, SUPER_TARGET_SET
    asset_type: str = Field(..., min_length=2, max_length=32)
    name: str = Field(..., min_length=2, max_length=255)
    source_account_id: Optional[str] = None
    payload: dict[str, Any] = Field(default_factory=dict)


class BulkCampRequest(BaseModel):
    model_config = {"extra": "allow"}

    account_ids: list[str] = Field(default_factory=list, description="Danh sách ID tài khoản (VD: ['act_123', 'act_456'])")
    campaign_name: str = Field("Chiến dịch mới", min_length=2, max_length=255, description="Tên chiến dịch")
    objective: str = Field("OUTCOME_ENGAGEMENT", description="OUTCOME_ENGAGEMENT | OUTCOME_LEADS | OUTCOME_SALES")
    base_budget: Decimal = Field(Decimal("500000"), gt=0, description="Ngân sách cơ sở")
    base_currency: str = Field("VND", description="Tiền tệ cơ sở (VND, USD...)")
    status: str = Field("ACTIVE", description="Trạng thái chiến dịch (ACTIVE hoặc PAUSED) per D-065")
    page_id: Optional[str] = Field(None, description="Fanpage ID")
    post_id: Optional[str] = Field(None, description="Post ID hoặc Story ID")
    targeting: Optional[dict[str, Any]] = Field(default_factory=dict, description="Cấu hình targeting")
    bid_strategy: Optional[str] = Field("LOWEST_COST_WITHOUT_CAP", description="Chiến lược đặt giá thầu")

    @model_validator(mode="before")
    @classmethod
    def normalize_bulk_camp_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        d = dict(data)
        # account_ids: account_ids, act_ids, accounts
        accs = d.get("account_ids") or d.get("act_ids") or d.get("accounts")
        if accs is not None and isinstance(accs, list):
            d["account_ids"] = [str(a).strip() for a in accs]

        # campaign_name: campaign_name, name
        cname = d.get("campaign_name") or d.get("name")
        if cname:
            d["campaign_name"] = str(cname).strip()

        # base_budget: base_budget, base_daily_budget_vnd, daily_budget, budget
        bbudget = d.get("base_budget") or d.get("base_daily_budget_vnd") or d.get("daily_budget") or d.get("budget")
        if bbudget is not None:
            d["base_budget"] = Decimal(str(bbudget))

        return d


class AccountAssignmentUpdateRequest(BaseModel):
    customer_id: Optional[int] = None
    additional_customer_ids: Optional[list[int]] = Field(default=None, max_length=50)
    service_fee_percent: Optional[Decimal] = Field(default=None, ge=0, le=100)


class ShareBmAccountsRequest(BaseModel):
    bm_id: str = Field(..., min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    customer_emails: list[str] = Field(min_length=1, max_length=50)
    bm_role: str = Field(default="EMPLOYEE")
    ad_account_tasks: list[str] = Field(default_factory=lambda: ["ADVERTISE", "ANALYZE"])
    account_ids: list[str] = Field(default_factory=list)
    customer_id: Optional[int] = None

    @model_validator(mode="after")
    def validate_share_request(self) -> "ShareBmAccountsRequest":
        allowed_roles = {"EMPLOYEE", "ADMIN", "FINANCE_EDITOR", "FINANCE_ANALYST", "DEVELOPER"}
        allowed_tasks = {"MANAGE", "ADVERTISE", "ANALYZE"}
        self.bm_role = self.bm_role.upper().strip()
        if self.bm_role not in allowed_roles:
            raise ValueError("Vai trò BM không hợp lệ.")
        self.ad_account_tasks = sorted({task.upper().strip() for task in self.ad_account_tasks})
        if not self.ad_account_tasks or not set(self.ad_account_tasks).issubset(allowed_tasks):
            raise ValueError("Quyền TKQC không hợp lệ.")
        email_pattern = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
        self.customer_emails = sorted({email.strip().lower() for email in self.customer_emails if email.strip()})
        if not self.customer_emails or any(not email_pattern.fullmatch(email) for email in self.customer_emails):
            raise ValueError("Danh sách email khách hàng không hợp lệ.")
        self.account_ids = sorted({str(account_id).replace("act_", "").strip() for account_id in self.account_ids if str(account_id).strip()})
        return self


@router.patch("/accounts/{account_id}")
def update_account_assignment(
    account_id: str,
    req: AccountAssignmentUpdateRequest,
    db: Session = Depends(get_db),
    current_staff: StaffUser = Depends(get_current_staff),
) -> dict[str, Any]:
    clean_id = account_id.replace("act_", "").strip()
    account = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == clean_id))
    if account is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản quảng cáo.")

    if "customer_id" in req.model_fields_set:
        customer = db.get(Customer, req.customer_id) if req.customer_id else None
        if req.customer_id and customer is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng.")
        account.customer_id = customer.id if customer else None
        if customer is not None and "service_fee_percent" not in req.model_fields_set:
            current_month_vn = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
            account.service_fee_rate = get_customer_fee_for_month(
                db, customer.id, current_month_vn, customer.fee_rate
            ).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    if "service_fee_percent" in req.model_fields_set:
        account.service_fee_rate = (
            (req.service_fee_percent / Decimal("100")).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            if req.service_fee_percent is not None
            else None
        )

    from app.services.customer_campaign_spend import set_members, reassign_campaigns, _ad_account
    if account.customer_id or req.additional_customer_ids:
        _ad_account(db, account, create=True)
    if req.additional_customer_ids is not None:
        try:
            set_members(db, account, req.additional_customer_ids)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    elif "customer_id" in req.model_fields_set:
        reassign_campaigns(db, account)

    log_staff_action(
        db,
        current_staff,
        "UPDATE_ACCOUNT",
        target_account_ids=[clean_id],
        detail=f"Đã cập nhật khách hàng hoặc phí dịch vụ của TKQC. Khách chính: {account.customer_id}; chạy chung: {sorted(link.customer_id for link in account.customer_links if link.active)}.",
    )
    db.commit()
    db.refresh(account)
    return {"success": True, "account": serialize_synced_ad_account(account), "message": "Đã lưu thay đổi TKQC."}


class CampaignOwnerUpdate(BaseModel):
    customer_id: Optional[int] = None
    automatic: bool = False


@router.get("/accounts/{account_id}/campaigns")
def account_campaigns(account_id: str, db: Session = Depends(get_db)):
    from app.models.campaign import Campaign
    from app.services.customer_campaign_spend import _ad_account
    account = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == account_id.removeprefix("act_")))
    if account is None:
        raise HTTPException(404, "Không tìm thấy TKQC.")
    ad = _ad_account(db, account, create=False)
    campaigns = db.scalars(select(Campaign).where(Campaign.ad_account_id == ad.id).order_by(Campaign.name)).all() if ad else []
    return [{"id": c.id, "meta_campaign_id": c.meta_campaign_id, "name": c.name,
             "customer_id": c.customer_id, "assignment_source": c.customer_assignment_source}
            for c in campaigns if not c.meta_campaign_id.startswith(("daily_sync_", "monthly_sync_"))]


@router.patch("/accounts/{account_id}/campaigns/{campaign_id}")
def update_campaign_owner(account_id: str, campaign_id: int, req: CampaignOwnerUpdate,
                          db: Session = Depends(get_db), staff: StaffUser = Depends(get_current_staff)):
    from app.models.campaign import Campaign
    from app.services.customer_campaign_spend import _ad_account, member_ids, assign_campaign
    account = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == account_id.removeprefix("act_")))
    ad = _ad_account(db, account, create=False) if account else None
    campaign = db.get(Campaign, campaign_id)
    if not ad or not campaign or campaign.ad_account_id != ad.id or campaign.meta_campaign_id.startswith(("daily_sync_", "monthly_sync_")):
        raise HTTPException(404, "Không tìm thấy Campaign trên TKQC.")
    if req.automatic:
        campaign.customer_assignment_source = None
        assign_campaign(db, account, campaign)
    elif req.customer_id in member_ids(account):
        campaign.customer_id = req.customer_id
        campaign.customer_assignment_source = "MANUAL"
        campaign.recognition_status = "CONFIRMED"
    else:
        raise HTTPException(422, "Chỉ gán Campaign cho khách đang được gắn trên chính TKQC.")
    log_staff_action(db, staff, "ASSIGN_CAMPAIGN_CUSTOMER", target_account_ids=[account.act_id],
                     detail=f"Campaign {campaign.meta_campaign_id}: khách {campaign.customer_id}, {campaign.customer_assignment_source}")
    db.commit()
    return {"success": True}


@router.post("/accounts/{account_id}/campaigns/sync")
def sync_account_campaigns(account_id: str, month: str = Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
                          db: Session = Depends(get_db), staff: StaffUser = Depends(get_current_staff)):
    from calendar import monthrange
    from datetime import date
    from app.connectors.meta import MetaAdsConnector
    from app.services.customer_campaign_spend import store_campaign_spend, uses_campaign_spend, record_campaign_sync_error
    from app.services.via_manager import decrypt_via_credentials
    account = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == account_id.removeprefix("act_")))
    if not account:
        raise HTTPException(404, "Không tìm thấy TKQC.")
    if not uses_campaign_spend(db, account):
        raise HTTPException(422, "Chỉ đồng bộ phân bổ Campaign cho TKQC chạy chung.")
    year, m = map(int, month.split("-"))
    start = date(year, m, 1)
    end = min(date(year, m, monthrange(year, m)[1]), datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date())
    if start > end:
        raise HTTPException(422, "Không đồng bộ tháng tương lai.")
    credentials = decrypt_via_credentials(account.via_profile.encrypted_credentials) if account.via_profile.encrypted_credentials else {}
    token = credentials.get("eaag_token") or credentials.get("access_token") or credentials.get("eaab_token")
    try:
        connector = MetaAdsConnector(use_mock=False)
        payload = connector.get_shared_account_campaign_data(account.act_id, start, end, access_token=token)
        with db.begin_nested():
            store_campaign_spend(db, account, start, end, payload)
    except Exception as exc:
        record_campaign_sync_error(db, account, start, end, exc)
        db.commit()
        raise HTTPException(502, f"Không đọc được Campaign từ Meta; giữ dữ liệu cũ: {exc}") from exc
    log_staff_action(db, staff, "SYNC_CAMPAIGN_SPEND", target_account_ids=[account.act_id], detail=f"Đọc Campaign {month}")
    db.commit()
    return {"success": True, "message": "Đã đồng bộ Campaign theo ngày và phân bổ cho khách."}


@router.post("/share-bm-accounts")
def share_bm_accounts(
    req: ShareBmAccountsRequest,
    db: Session = Depends(get_db),
    current_staff: StaffUser = Depends(get_current_staff),
) -> dict[str, Any]:
    if req.bm_role == "ADMIN" and current_staff.role != "OWNER":
        raise HTTPException(status_code=403, detail="Chỉ OWNER được cấp vai trò ADMIN cho BM.")

    account_ids = list(req.account_ids)
    if req.customer_id:
        customer = db.get(Customer, req.customer_id)
        if customer is None:
            raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng đã chọn.")
        assigned_ids = db.scalars(
            select(SyncedAdAccount.act_id).where(SyncedAdAccount.customer_id == req.customer_id)
        ).all()
        account_ids = sorted(set(account_ids).union(assigned_ids))
    if not account_ids:
        raise HTTPException(status_code=422, detail="Chưa chọn tài khoản quảng cáo để cấp quyền.")

    accounts = db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_(account_ids))).all()
    found_ids = {account.act_id for account in accounts}
    if not accounts:
        raise HTTPException(status_code=404, detail="Không tìm thấy TKQC phù hợp trong cơ sở dữ liệu.")
    if current_staff.role == "STAFF_SUPPORT":
        permitted = set(current_staff.assigned_customer_ids or [])
        if any(account.customer_id not in permitted for account in accounts):
            raise HTTPException(status_code=403, detail="Bạn không được cấp quyền cho TKQC ngoài khách hàng phụ trách.")

    bm = db.scalar(select(SyncedBM).where(SyncedBM.bm_id == req.bm_id).order_by(SyncedBM.id))
    via = bm.via_profile if bm else accounts[0].via_profile
    if via is None:
        raise HTTPException(status_code=409, detail="Không tìm thấy VIA có thể xử lý BM này.")

    payload = {
        "bm_id": req.bm_id,
        "customer_emails": req.customer_emails,
        "bm_role": req.bm_role,
        "ad_account_tasks": req.ad_account_tasks,
        "account_ids": sorted(found_ids),
    }
    command = RemoteViaCommand(
        via_id=via.id,
        via_uid=via.uid,
        act_id=f"act_{accounts[0].act_id}",
        ad_account_id=f"act_{accounts[0].act_id}",
        customer_id=req.customer_id,
        draft_name=f"Chia sẻ BM {req.bm_id}",
        command_type="SHARE_BM_ACCOUNTS",
        payload=payload,
        payload_json=json.dumps(payload, ensure_ascii=False),
        status="PENDING",
    )
    db.add(command)
    db.flush()
    log_staff_action(
        db,
        current_staff,
        "SHARE_BM",
        target_bm_id=req.bm_id,
        target_account_ids=sorted(found_ids),
        recipient_info=", ".join(req.customer_emails),
        detail=f"Đã xếp lệnh Extension {command.public_id}.",
    )
    db.commit()

    missing_ids = sorted(set(account_ids) - found_ids)
    results = [{"account_id": account_id, "status": "PENDING"} for account_id in sorted(found_ids)]
    results.extend({"account_id": account_id, "status": "NOT_FOUND"} for account_id in missing_ids)
    return {
        "success": True,
        "command_id": command.public_id,
        "results": results,
        "invite_link": f"https://business.facebook.com/settings/people/?business_id={req.bm_id}",
        "message": f"Đã xếp lệnh chia sẻ BM và {len(found_ids)} TKQC để Extension xử lý.",
    }


class ImportRawViasRequest(BaseModel):
    raw_vias_text: str
    auto_login_and_scan: bool = True
    proxy_url: Optional[str] = None


@router.post("/import-raw-vias-and-sync")
def import_raw_vias_and_sync(
    req: ImportRawViasRequest,
    db: Session = Depends(get_db),
    current_staff: StaffUser = Depends(get_current_staff),
) -> dict[str, Any]:
    """Nạp danh sách VIA thô (uid|pass|2fa|mail...), tự động vượt 2FA, trích xuất Cookie/Token và quét sâu toàn bộ tài sản."""
    from app.services.via_auto_login import (
        auto_login_and_harvest_via,
        parse_bulk_raw_vias,
    )
    from app.services.via_manager import decrypt_via_credentials, encrypt_via_credentials

    parsed_list = parse_bulk_raw_vias(req.raw_vias_text)
    if not parsed_list:
        raise HTTPException(
            status_code=422,
            detail="Không có dòng nguyên liệu VIA hợp lệ nào được tìm thấy. Định dạng chuẩn: uid|pass|2fa|mail|passmail|mailbackup|passmailbackup",
        )

    saved_vias: list[ViaProfile] = []
    results: list[dict[str, Any]] = []

    for item in parsed_list:
        uid = str(item["uid"]).strip()
        via = db.scalar(select(ViaProfile).where(ViaProfile.uid == uid))
        creds = {
            "password": item.get("password") or item.get("fb_password") or "",
            "two_fa_secret": item.get("two_fa_secret") or "",
            "email": item.get("email") or "",
            "email_password": item.get("email_password") or "",
            "backup_email": item.get("backup_email") or "",
            "backup_email_password": item.get("backup_email_password") or "",
            "raw_line": item.get("raw_line") or "",
            "cookie": item.get("cookie") or "",
            "access_token": item.get("access_token") or "",
            "eaag_token": item.get("eaag_token") or "",
            "eaab_token": item.get("eaab_token") or "",
            "fb_dtsg": item.get("fb_dtsg") or "",
        }

        if not via:
            via = ViaProfile(
                uid=uid,
                profile_name=f"VIA {uid}",
                profile_dir=f"data/browser_profiles/{uid}",
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
                encrypted_credentials=encrypt_via_credentials(creds),
                proxy_config=req.proxy_url,
                proxy_status="UNKNOWN" if req.proxy_url else "NONE",
                uid_live_status="LIVE" if item.get("cookie") or item.get("access_token") else "UNKNOWN",
                token_status="ACTIVE" if item.get("access_token") else "NONE",
                login_status="PENDING",
            )
            db.add(via)
            db.flush()
        else:
            old_creds = decrypt_via_credentials(via.encrypted_credentials) if via.encrypted_credentials else {}
            for k, v in creds.items():
                if v or k not in old_creds:
                    old_creds[k] = v
            via.encrypted_credentials = encrypt_via_credentials(old_creds)
            if req.proxy_url:
                via.proxy_config = req.proxy_url
            db.flush()

        saved_vias.append(via)

    db.commit()

    for via in saved_vias:
        if req.auto_login_and_scan:
            try:
                res = auto_login_and_harvest_via(via, session=db, proxy_url=req.proxy_url)
                res_dict = via.to_safe_dict(role=current_staff.role)
                res_dict["message"] = res.get("message")
                results.append(res_dict)
            except Exception as login_err:
                logger.warning("Lỗi auto login VIA %s: %s", via.uid, login_err)
                via.login_status = "PENDING"
                via.last_login_error = str(login_err)
                db.commit()
                res_dict = via.to_safe_dict(role=current_staff.role)
                res_dict["message"] = f"Lỗi: {login_err}"
                results.append(res_dict)
        else:
            results.append(via.to_safe_dict(role=current_staff.role))

    log_staff_action(
        db,
        current_staff,
        "IMPORT_RAW_VIAS",
        detail=f"Đã nạp {len(saved_vias)} VIA thô và kích hoạt quét tài sản (auto_login={req.auto_login_and_scan}).",
    )
    db.commit()

    return {
        "success": True,
        "imported_count": len(results),
        "results": results,
        "message": f"Đã nạp và xử lý thành công {len(results)} VIA.",
    }


# ==============================================================================
# 1. WORKFLOW ENGINE (PILLAR 2)
# ==============================================================================

@router.get("/workflows")
def list_workflows(
    category: Optional[str] = Query(None, description="Lọc theo danh mục: Quản lý TKQC, Bảo mật BM..."),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Lấy danh sách 69+ quy trình tự động hóa mẫu (Workflows) và quy trình tùy chỉnh."""
    # Đảm bảo preset đã được khởi tạo
    seed_workflow_presets(db)

    query = select(WorkflowTemplate)
    if category:
        query = query.where(WorkflowTemplate.category == category)
    query = query.order_by(WorkflowTemplate.category.asc(), WorkflowTemplate.id.asc())

    templates = db.scalars(query).all()
    categories_set = sorted(list({t.category for t in templates}))

    items = [
        {
            "id": t.id,
            "code": t.code,
            "name": t.name,
            "category": t.category,
            "steps": t.steps,
            "jitter_min_ms": t.jitter_min_ms,
            "jitter_max_ms": t.jitter_max_ms,
            "is_builtin": t.is_builtin,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in templates
    ]

    return {
        "workflows": items,
        "total": len(items),
        "categories": categories_set,
    }


@router.post("/workflows")
def create_custom_workflow(
    req: WorkflowCreateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Tạo mới một quy trình tùy chỉnh (Custom Workflow) vào thư viện tác vụ."""
    existing = db.scalar(select(WorkflowTemplate).where(WorkflowTemplate.code == req.code))
    if existing:
        raise HTTPException(status_code=400, detail=f"Mã quy trình '{req.code}' đã tồn tại.")

    tmpl = WorkflowTemplate(
        code=req.code,
        name=req.name,
        category=req.category,
        steps=req.steps,
        jitter_min_ms=req.jitter_min_ms,
        jitter_max_ms=req.jitter_max_ms,
        is_builtin=False,
    )
    db.add(tmpl)
    db.commit()
    db.refresh(tmpl)

    return {
        "success": True,
        "id": tmpl.id,
        "code": tmpl.code,
        "name": tmpl.name,
        "workflow": {
            "id": tmpl.id,
            "code": tmpl.code,
            "name": tmpl.name,
            "category": tmpl.category,
            "steps": tmpl.steps,
            "jitter_min_ms": tmpl.jitter_min_ms,
            "jitter_max_ms": tmpl.jitter_max_ms,
            "is_builtin": tmpl.is_builtin,
            "created_at": tmpl.created_at.isoformat() if tmpl.created_at else None,
        },
        "message": f"Đã tạo thành công quy trình '{tmpl.name}'.",
    }


# ==============================================================================
# 2. ADS SAVE (PILLAR 4)
# ==============================================================================

@router.get("/ads-save")
def list_saved_ad_assets(
    asset_type: Optional[str] = Query(None, description="AUDIENCE | AD_POST | SUPER_TARGET_SET"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Danh sách các tài sản quảng cáo đã lưu trữ (Target Audience, Ad Post Creative, Super Target Set)."""
    query = select(SavedAdAsset)
    if asset_type:
        query = query.where(SavedAdAsset.asset_type == asset_type.upper())
    query = query.order_by(SavedAdAsset.id.desc())

    assets = db.scalars(query).all()
    items = [
        {
            "id": a.id,
            "asset_type": a.asset_type,
            "name": a.name,
            "source_account_id": a.source_account_id,
            "payload": a.payload,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in assets
    ]
    return {"assets": items, "total": len(items)}


@router.post("/ads-save")
def save_ad_asset(
    req: SavedAssetCreateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Lưu trữ một tài sản quảng cáo để tái sử dụng xuyên suốt các tài khoản."""
    asset = SavedAdAsset(
        asset_type=req.asset_type.upper(),
        name=req.name,
        source_account_id=req.source_account_id,
        payload=req.payload,
    )
    db.add(asset)
    db.commit()
    db.refresh(asset)
    return {
        "success": True,
        "id": asset.id,
        "name": asset.name,
        "asset_type": asset.asset_type,
        "asset": {
            "id": asset.id,
            "name": asset.name,
            "asset_type": asset.asset_type,
            "source_account_id": asset.source_account_id,
            "payload": asset.payload,
            "created_at": asset.created_at.isoformat() if asset.created_at else None,
        },
        "message": f"Đã lưu tài sản '{asset.name}' thành công.",
    }


@router.delete("/ads-save/{asset_id}")
def delete_saved_ad_asset(
    asset_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Xóa bỏ một tài sản quảng cáo đã lưu."""
    asset = db.get(SavedAdAsset, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="Không tìm thấy tài sản lưu trữ.")
    db.delete(asset)
    db.commit()
    return {"success": True, "message": "Đã xóa tài sản quảng cáo thành công."}


# ==============================================================================
# 3. SUPER TARGET EXPLORER (PILLAR 2)
# ==============================================================================

@router.get("/super-target")
def explore_super_targets(
    keyword: str = Query(..., min_length=1, description="Từ khóa tìm kiếm sở thích"),
    limit: int = Query(500, ge=1, le=1000, description="Số lượng kết quả (tối đa 1000)"),
) -> dict[str, Any]:
    """Tra cứu thư viện sở thích Meta ẩn 500+ items (vượt qua giới hạn 25 items của Ads Manager)."""
    kw = keyword.strip()
    results = []

    # Thử gọi Meta Graph API trực tiếp nếu có token
    access_token = settings.meta_access_token
    if access_token:
        try:
            url = f"https://graph.facebook.com/{settings.meta_api_version}/search"
            params = {
                "type": "adinterest",
                "q": kw,
                "limit": limit,
                "access_token": access_token,
            }
            with httpx.Client(timeout=8.0) as client:
                resp = client.get(url, params=with_appsecret_proof(params))
                if resp.status_code == 200:
                    data = resp.json().get("data", [])
                    for item in data:
                        results.append({
                            "id": str(item.get("id")),
                            "name": item.get("name"),
                            "audience_size_lower_bound": item.get("audience_size_lower_bound") or item.get("audience_size", 0),
                            "audience_size_upper_bound": item.get("audience_size_upper_bound") or item.get("audience_size", 0),
                            "path": item.get("path") or [item.get("name")],
                            "topic": item.get("topic") or "General Interest",
                            "source": "META_GRAPH_LIVE",
                        })
        except Exception as exc:
            logger.warning("Không thể gọi Graph API Live cho Super Target: %s", exc)

    # Nếu không có live data hoặc đang ở mock mode: sinh danh sách phong phú dựa trên từ khóa
    if not results:
        base_niches = [
            f"{kw} cao cấp",
            f"{kw} giá sỉ",
            f"{kw} xuất khẩu",
            f"Kinh doanh {kw}",
            f"Thương mại điện tử {kw}",
            f"Đầu tư {kw}",
            f"Phụ kiện {kw}",
            f"{kw} chính hãng",
            f"{kw} nhập khẩu",
            f"Hội yêu thích {kw}",
            f"Diễn đàn {kw} Việt Nam",
            f"Cộng đồng {kw}",
            f"Chăm sóc {kw}",
            f"Dịch vụ {kw} chuyên nghiệp",
            f"Xu hướng {kw} 2026",
            f"{kw} Marketing Online",
            f"{kw} công nghệ mới",
            f"{kw} thời trang & làm đẹp",
            f"{kw} lifestyle",
            f"{kw} thông minh",
        ]
        import hashlib
        for idx, niche in enumerate(base_niches):
            h = int(hashlib.md5(f"{kw}_{niche}".encode()).hexdigest(), 16)
            lower = 150000 + (h % 3500000)
            upper = lower + 200000 + (h % 1500000)
            results.append({
                "id": str(6000000000000 + (h % 9000000000)),
                "name": niche,
                "audience_size_lower_bound": lower,
                "audience_size_upper_bound": upper,
                "path": ["Interests", "Business & Industry", niche],
                "topic": f"Niche {kw}",
                "source": "SUPER_TARGET_ENGINE",
            })

    return {
        "success": True,
        "keyword": kw,
        "count": len(results),
        "total": len(results),
        "data": results,
        "interests": results,
    }


# ==============================================================================
# 4. BULK CAMP & MULTI-ACCOUNT CURRENCY CONVERSION (PILLAR 2)
# ==============================================================================

EXCHANGE_RATES_TO_VND = {
    "VND": Decimal("1"),
    "USD": Decimal("25400"),
    "EUR": Decimal("27200"),
    "THB": Decimal("730"),
    "PHP": Decimal("440"),
    "SGD": Decimal("19200"),
}


def convert_budget(amount: Decimal, from_curr: str, to_curr: str) -> Decimal:
    """Quy đổi ngân sách chính xác theo đơn vị tiền tệ của tài khoản quảng cáo đích."""
    from_c = from_curr.upper()
    to_c = to_curr.upper()
    if from_c == to_c:
        return amount

    vnd_rate_from = EXCHANGE_RATES_TO_VND.get(from_c, Decimal("25400"))
    vnd_rate_to = EXCHANGE_RATES_TO_VND.get(to_c, Decimal("25400"))

    # Đổi sang VND
    amount_in_vnd = amount * vnd_rate_from
    # Đổi từ VND sang target currency
    target_amount = amount_in_vnd / vnd_rate_to

    if to_c in ("USD", "EUR", "SGD"):
        return target_amount.quantize(Decimal("0.01"))
    return target_amount.quantize(Decimal("1"))


@router.post("/bulk-camp")
def create_bulk_campaigns(
    req: BulkCampRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Phát lệnh tạo chiến dịch / boost bài viết đồng loạt đa tài khoản, tự quy đổi tiền tệ và linh hoạt ACTIVE/PAUSED (D-065)."""
    campaign_status = req.status.upper()
    if campaign_status not in ("ACTIVE", "PAUSED"):
        campaign_status = "ACTIVE"

    enqueued_list = []
    base_curr = req.base_currency.upper()

    for raw_act in req.account_ids:
        act_id = raw_act.strip()
        clean_act = act_id.replace("act_", "")

        # Tra cứu tiền tệ của tài khoản
        synced_acc = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == clean_act))
        target_currency = (synced_acc.currency if synced_acc and synced_acc.currency else "VND").upper()

        local_budget = convert_budget(req.base_budget, from_curr=base_curr, to_curr=target_currency)

        command_payload = {
            "campaign_name": req.campaign_name,
            "objective": req.objective,
            "daily_budget": str(local_budget),
            "currency": target_currency,
            "status": campaign_status,
            "page_id": req.page_id,
            "post_id": req.post_id,
            "targeting": req.targeting or {},
            "bid_strategy": req.bid_strategy or "LOWEST_COST_WITHOUT_CAP",
            "source_base_budget": str(req.base_budget),
            "source_base_currency": base_curr,
        }

        # Tìm UID của VIA sở hữu tài khoản nếu có
        via_uid = "*"
        if synced_acc and synced_acc.via_profile:
            via_uid = synced_acc.via_profile.uid

        cmd = RemoteViaCommand(
            via_uid=via_uid,
            act_id=f"act_{clean_act}",
            ad_account_id=f"act_{clean_act}",
            command_type="SET_CAMP",
            payload=command_payload,
            payload_json=json.dumps(command_payload, ensure_ascii=False),
            status="PENDING",
            requested_by_telegram="BULK_CAMP_OPERATOR",
        )
        db.add(cmd)
        enqueued_list.append({
            "act_id": clean_act,
            "full_act_id": f"act_{clean_act}",
            "currency": target_currency,
            "local_budget": str(local_budget),
            "budget_in_currency": float(local_budget),
            "status": campaign_status,
        })

    db.commit()

    return {
        "success": True,
        "campaign_name": req.campaign_name,
        "status": campaign_status,
        "total_accounts": len(enqueued_list),
        "enqueued_accounts": enqueued_list,
        "results": enqueued_list,
        "message": f"Đã xếp lệnh lên camp '{req.campaign_name}' ({campaign_status}) cho {len(enqueued_list)} tài khoản thành công.",
    }


adscheck_router = APIRouter(
    prefix="/adscheck",
    tags=["adscheck"],
    dependencies=[Depends(require_adscheck_read_access)],
)


class SpendCapUpdateRequest(BaseModel):
    spend_cap: Optional[Decimal] = Field(None, ge=0)
    source_mode: str = Field("api", description="'api' (Meta Chính thức) | 'token' (Cookie / EAAG / EAAB)")
    access_token: Optional[str] = Field(None, description="Token EAAG/EAAB nhập tay (tùy chọn)")


@adscheck_router.get("/data")
def get_adscheck_data_endpoint(
    request: Request,
    via_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.via_manager import holder_via_sql_filter

    q = select(SyncedAdAccount).order_by(SyncedAdAccount.id.desc())
    if via_id is not None:
        q = q.where(holder_via_sql_filter(SyncedAdAccount, via_id))
    ext_ctx = getattr(request.state, "extension_key_ctx", None) or {}
    if ext_ctx.get("customer_id") is not None:
        q = q.where(SyncedAdAccount.customer_id == ext_ctx["customer_id"])
    rows = db.scalars(q).all()
    return {"items": [serialize_synced_ad_account(r) for r in rows]}


@adscheck_router.post("/accounts/{act_id}/spend-cap")
def update_ad_account_spend_cap_endpoint(
    act_id: str,
    body: SpendCapUpdateRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.connectors.meta import MetaAdsConnector, MetaAPIError, MetaWriteDenied, guard_meta_write
    from app.services.meta_tokens import build_job_connector, mock_blocked
    from app.services.via_manager import decrypt_via_credentials

    clean_act = str(act_id).replace("act_", "").strip()
    try:
        guard_meta_write([clean_act])
    except MetaWriteDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    acc = db.scalar(
        select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([clean_act, f"act_{clean_act}"]))
    )
    if acc is None:
        raise HTTPException(404, f"Không tìm thấy tài khoản {clean_act}")

    currency = (acc.currency or "USD").upper()
    mode = (body.source_mode or "api").strip().lower()
    if mode not in {"api", "token"}:
        mode = "api"
    conn = build_job_connector(db)
    last_err: Optional[str] = None
    updated = False

    if mode == "api":
        if not mock_blocked(conn):
            try:
                conn.update_ad_account_spend_cap(clean_act, body.spend_cap, currency=currency)
                updated = True
            except MetaAPIError as exc:
                if isinstance(exc, MetaWriteDenied):
                    raise HTTPException(403, str(exc)) from exc
                last_err = str(exc)
    else:
        manual_tok = str(body.access_token or "").strip()
        if manual_tok:
            try:
                manual_conn = MetaAdsConnector(access_token=manual_tok, use_mock=False)
                manual_conn.update_ad_account_spend_cap(clean_act, body.spend_cap, currency=currency)
                updated = True
            except Exception as exc:
                if isinstance(exc, MetaWriteDenied):
                    raise HTTPException(403, str(exc)) from exc
                last_err = str(exc)

        if not updated:
            from app.services.via_manager import parse_holder_via_ids

            candidate_via_ids = parse_holder_via_ids(acc.holder_via_ids_json, acc.via_profile_id)
            for candidate_vid in candidate_via_ids:
                via = db.get(ViaProfile, candidate_vid)
                if not via or not via.encrypted_credentials:
                    continue
                if candidate_vid != acc.via_profile_id and via.uid_live_status != "LIVE":
                    continue
                try:
                    creds = decrypt_via_credentials(via.encrypted_credentials)
                    raw_tok = creds.get("access_token") or creds.get("eaag_token") or creds.get("eaab_token")
                    tok = str(raw_tok).strip() if raw_tok else ""
                    if tok:
                        via_conn = MetaAdsConnector(access_token=tok, use_mock=False)
                        via_conn.update_ad_account_spend_cap(clean_act, body.spend_cap, currency=currency)
                        updated = True
                        break
                except Exception as exc:
                    if isinstance(exc, MetaWriteDenied):
                        raise HTTPException(403, str(exc)) from exc
                    last_err = str(exc)

    if not updated and conn.mode == "mock" and settings.app_env == "local":
        # Local mock mode fallback
        updated = True

    if not updated:
        raise HTTPException(400, f"Không cập nhật được giới hạn chi tiêu trên Meta: {last_err or 'Thiếu token hợp lệ'}")

    acc.spend_cap = float(body.spend_cap) if body.spend_cap is not None and body.spend_cap > 0 else 0.0
    db.commit()
    return {
        "ok": True,
        "account": serialize_synced_ad_account(acc),
        "message": (
            f"Đã gỡ giới hạn chi tiêu cho {clean_act}."
            if not acc.spend_cap
            else f"Đã đặt giới hạn chi tiêu {acc.spend_cap:,.2f} {currency} cho {clean_act}."
        ),
    }


class BridgeFallbackScanRequest(BaseModel):
    source_mode: str = Field("token", description="'api' (Meta Chính thức) | 'token' (Cookie / EAAG / EAAB)")
    access_token: Optional[str] = Field(None, description="Token EAAG/EAAB nhập tay hoặc từ trình duyệt")
    via_uid: Optional[str] = Field(None, description="UID của VIA đang mở")
    act_ids: Optional[list[str]] = Field(None, description="Danh sách ID tài khoản cần quét chi tiết")


class BridgeSpendCapSyncRequest(BaseModel):
    act_id: str
    spend_cap: Optional[Decimal] = Field(None, ge=0)
    update_on_meta: bool = False
    source_mode: str = Field("token", description="'api' | 'token'")
    access_token: Optional[str] = None


bridge_adscheck_router = APIRouter(
    prefix="/adscheck",
    tags=["adscheck-bridge"],
    dependencies=[Depends(require_bridge_token)],
)


@bridge_adscheck_router.post("/bridge-fallback-scan")
def bridge_fallback_scan_endpoint(
    body: BridgeFallbackScanRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Quét TKQC bằng Token/API trên Server làm fallback khi Extension bị chặn/lỗi."""
    from app.connectors.meta import MetaAdsConnector, MetaAPIError
    from app.services.meta_tokens import build_job_connector, mock_blocked
    from app.services.via_manager import decrypt_via_credentials

    mode = (body.source_mode or "token").strip().lower()
    if mode not in {"api", "token"}:
        mode = "token"
    tok = str(body.access_token or "").strip()
    conn: Optional[MetaAdsConnector] = None
    source = "server_api"

    if mode == "api":
        sys_conn = build_job_connector(db)
        if not mock_blocked(sys_conn):
            conn = sys_conn
            source = "server_system_token" if sys_conn.mode != "mock" else "mock"
    else:
        if tok:
            conn = MetaAdsConnector(access_token=tok, use_mock=False)
            source = "manual_token"
        else:
            from app.services.via_manager import parse_holder_via_ids

            candidate_vias: list[ViaProfile] = []
            seen_vids: set[int] = set()
            if body.via_uid:
                primary_via = db.scalar(select(ViaProfile).where(ViaProfile.uid == str(body.via_uid).strip()))
                if primary_via:
                    candidate_vias.append(primary_via)
                    seen_vids.add(primary_via.id)
            if body.act_ids:
                clean_acts = [str(x).replace("act_", "").strip() for x in body.act_ids if str(x).strip()]
                if clean_acts:
                    matched_accs = db.scalars(
                        select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_(clean_acts))
                    ).all()
                    for m_acc in matched_accs:
                        for vid in parse_holder_via_ids(m_acc.holder_via_ids_json, m_acc.via_profile_id):
                            if vid in seen_vids:
                                continue
                            backup_via = db.get(ViaProfile, vid)
                            if backup_via and backup_via.uid_live_status == "LIVE":
                                candidate_vias.append(backup_via)
                                seen_vids.add(vid)
            for cand_via in candidate_vias:
                if not cand_via.encrypted_credentials:
                    continue
                try:
                    creds = decrypt_via_credentials(cand_via.encrypted_credentials)
                    via_tok = str(
                        creds.get("access_token") or creds.get("eaag_token") or creds.get("eaab_token") or ""
                    ).strip()
                    if via_tok:
                        conn = MetaAdsConnector(access_token=via_tok, use_mock=False)
                        source = "via_stored_token" if cand_via.uid == body.via_uid else "via_backup_token"
                        break
                except Exception:
                    pass
        if conn is None and settings.app_env != "production":
            sys_conn = build_job_connector(db)
            if sys_conn.mode == "mock":
                conn = sys_conn
                source = "mock"

    items: list[dict[str, Any]] = []
    api_error: Optional[str] = None
    if conn is not None and conn.mode != "mock":
        try:
            raw_list = (
                [{"id": f"act_{str(x).replace('act_', '').strip()}"} for x in (body.act_ids or [])]
                if body.act_ids
                else conn.get_ad_accounts()
            )
            for row in raw_list[:100]:
                aid = str(row.get("id") or row.get("account_id") or "").replace("act_", "").strip()
                if not aid:
                    continue
                try:
                    health = conn.get_ad_account_billing_health(aid)
                    items.append(health)
                except MetaAPIError:
                    if row.get("name"):
                        items.append({**row, "act_id": aid, "account_id": aid})
            return {"ok": True, "source": source, "count": len(items), "items": items}
        except MetaAPIError as exc:
            api_error = str(exc)
            if tok:
                raise HTTPException(400, f"Lỗi quét Meta API từ Server: {exc}")

    # Fallback trả danh sách SyncedAdAccount đã lưu trong DB cho via_uid nếu đang không có token live
    if body.via_uid:
        from app.services.via_manager import holder_via_sql_filter

        via = db.scalar(select(ViaProfile).where(ViaProfile.uid == str(body.via_uid).strip()))
        if via:
            rows = db.scalars(
                select(SyncedAdAccount)
                .where(holder_via_sql_filter(SyncedAdAccount, via.id))
                .order_by(SyncedAdAccount.id.desc())
            ).all()
            if rows:
                return {
                    "ok": True,
                    "source": "db_cache",
                    "count": len(rows),
                    "items": [serialize_synced_ad_account(r) for r in rows],
                }

    if conn is not None and conn.mode == "mock" and settings.app_env != "production":
        mock_rows = conn.get_ad_accounts()
        return {"ok": True, "source": "mock", "count": len(mock_rows), "items": mock_rows}

    raise HTTPException(
        400,
        api_error or "Chưa có Token hợp lệ trên Server. Hãy nhập tay Token EAAG/EAAB hoặc chuyển sang chế độ Extension.",
    )


@bridge_adscheck_router.post("/bridge-spend-cap")
def bridge_spend_cap_endpoint(
    body: BridgeSpendCapSyncRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Đồng bộ (hoặc cập nhật qua server) Spend Cap từ Extension qua X-Bridge-Token."""
    clean_act = str(body.act_id).replace("act_", "").strip()
    if body.update_on_meta:
        return update_ad_account_spend_cap_endpoint(
            act_id=clean_act,
            body=SpendCapUpdateRequest(
                spend_cap=body.spend_cap,
                source_mode=body.source_mode,
                access_token=body.access_token,
            ),
            db=db,
        )

    acc = db.scalar(
        select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_([clean_act, f"act_{clean_act}"]))
    )
    if acc is None:
        raise HTTPException(404, f"Không tìm thấy tài khoản {clean_act} trên CRM. Hãy Đồng bộ lên CRM trước.")
    acc.spend_cap = float(body.spend_cap) if body.spend_cap is not None and body.spend_cap > 0 else 0.0
    db.commit()
    return {"ok": True, "account": serialize_synced_ad_account(acc)}


@adscheck_router.post("/sync-c4-customers", dependencies=[Depends(require_local_admin_or_owner)])
def sync_all_c4_customers_endpoint(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Quét cột C4:C của toàn bộ khách hàng (Sheet nội bộ + Sheet Team) và tự động gán TKQC chưa có chủ."""
    from app.services.customer_sheets import sync_customer_ad_accounts_from_sheets

    res = sync_customer_ad_accounts_from_sheets(db, actor="adscheck_manual_c4_sync")
    db.commit()
    return {"ok": True, **res}
