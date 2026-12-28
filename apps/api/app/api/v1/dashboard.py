"""Dashboard + quản lý khách/ad account (S5, D-032). Chỉ đọc cho dashboard;
ghi tài khoản (assign/replace/cost) qua service accounts.py, có audit log.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.db import get_db
from app.core.local_admin import require_local_admin_or_owner
from app.core.security import get_current_staff, get_optional_current_staff, has_permission, resolve_staff_scope
from app.models import AdAccount, Approval, AuditLog, Customer, StaffUser
from app.connectors.sheets import parse_spreadsheet_url
from app.services import accounts as account_service
from app.services import customer_deletion
from app.services import dashboard as dashboard_service
from app.services import operations_overview as operations_service
from app.services import treasury as treasury_service

router = APIRouter()


def _lock_sqlite_assignments(db: Session) -> None:
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))


# --- dashboard (read-only) ---


@router.get("/dashboard/overview")
def dashboard_overview(
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    scope = resolve_staff_scope(db, current_staff)
    allowed_ids = None if scope["is_admin"] else set(scope["customer_ids"])
    return dashboard_service.overview(db, allowed_customer_ids=allowed_ids)


@router.get("/dashboard/operational")
def dashboard_operational(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    target_date: Optional[date] = Query(None, alias="date"),
    force_refresh: bool = False,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="Ngày bắt đầu phải trước hoặc bằng ngày kết thúc")
    scope = resolve_staff_scope(db, current_staff)
    allowed_ids = None if scope["is_admin"] else set(scope["customer_ids"])
    res = dashboard_service.operational_dashboard(
        db,
        date_from=date_from,
        date_to=date_to,
        target_date=target_date,
        force_refresh=force_refresh,
        allowed_customer_ids=allowed_ids,
        include_treasury=scope["is_admin"],
    )
    if not res.get("frozen_cache"):
        db.commit()
    return res


@router.get("/dashboard/customer-finance")
def dashboard_customer_finance(
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.dashboard_customer_finance import VN_TZ, customer_finance

    end = date_to or date_from or datetime.now(VN_TZ).date()
    start = date_from or end
    if start > end:
        raise HTTPException(400, "Ngày bắt đầu phải trước hoặc bằng ngày kết thúc")
    scope = resolve_staff_scope(db, current_staff)
    return customer_finance(db, start, end, allowed_customer_ids=None if scope["is_admin"] else set(scope["customer_ids"]))


@router.post("/dashboard/refresh-live-spend", dependencies=[Depends(get_current_staff)])
def dashboard_refresh_live_spend(target_date: Optional[date] = None, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Làm mới nhanh chi tiêu & ngưỡng thanh toán từ Meta cho các TKQC LIVE đã gán khách."""
    from sqlalchemy import delete
    from app.models.app_setting import AppSetting
    from app.services.meta_tokens import build_job_connector
    from app.services.via_manager import sync_assigned_live_accounts_batch_insights

    try:
        connector = build_job_connector(db)
        res = sync_assigned_live_accounts_batch_insights(db, connector=connector, target_date=target_date)
        db.execute(delete(AppSetting).where(AppSetting.key.like("dashboard_frozen:%")))
        db.commit()
        return {"ok": not res.get("failed_count"), **res}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return {
            "ok": False,
            "updated": 0,
            "updated_count": 0,
            "failed_count": 1,
            "errors": [f"{type(exc).__name__}: {exc}"],
        }


class UiPreferencesUpdate(BaseModel):
    display_currency: Optional[str] = Field(None, pattern=r"^(VND|USD)$")
    fx_rates: Optional[dict[str, float]] = None
    dashboard_date: Optional[str] = Field(None, max_length=16)
    customers_month: Optional[str] = Field(None, max_length=16)
    staff_month: Optional[str] = Field(None, max_length=16)
    filters: Optional[dict[str, Any]] = None


@router.get("/preferences/ui")
def get_ui_preferences_endpoint(
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.app_settings import get_ui_preferences

    return get_ui_preferences(db, user_key=f"staff:{current_staff.id}")


@router.put("/preferences/ui")
def update_ui_preferences_endpoint(
    payload: UiPreferencesUpdate,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.app_settings import update_ui_preferences

    patch = payload.model_dump(exclude_unset=True)
    if patch.get("fx_rates") is not None and current_staff.role not in ("OWNER", "ADMIN"):
        raise HTTPException(status_code=403, detail="Chỉ OWNER hoặc ADMIN mới được cập nhật tỷ giá quy đổi.")
    return update_ui_preferences(
        db,
        patch,
        user_key=f"staff:{current_staff.id}",
        updated_by=current_staff.username,
    )


class MonthlyRatesUpdate(BaseModel):
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    fx_rates: dict[str, float]


@router.get("/preferences/monthly-rates", dependencies=[Depends(get_current_staff)])
def get_monthly_rates_endpoint(
    month: Optional[str] = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.services.app_settings import get_fx_rates_for_month

    target_month = month or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
    return {"month": target_month, "fx_rates": get_fx_rates_for_month(db, target_month)}


@router.put("/preferences/monthly-rates")
def update_monthly_rates_endpoint(
    payload: MonthlyRatesUpdate,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.app_settings import set_fx_rates_for_month

    if current_staff.role not in ("OWNER", "ADMIN"):
        raise HTTPException(status_code=403, detail="Chỉ OWNER hoặc ADMIN mới được cập nhật tỷ giá quy đổi.")
    rates = set_fx_rates_for_month(db, payload.month, payload.fx_rates, updated_by=current_staff.username)
    return {"month": payload.month, "fx_rates": rates}


class MonthlyFeeUpdate(BaseModel):
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    fee_rate: float = Field(..., ge=0, le=1)


class BulkMonthlyFeeUpdate(BaseModel):
    customer_ids: list[int] = Field(..., min_length=1)
    month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    fee_rate: float = Field(..., ge=0, le=1)
    also_update_default: bool = False


@router.put("/customers/monthly-fee/bulk", dependencies=[Depends(get_current_staff)])
def bulk_update_customer_monthly_fee_endpoint(
    payload: BulkMonthlyFeeUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from decimal import Decimal
    from app.services.app_settings import set_customer_fee_for_month

    rate_dec = Decimal(str(payload.fee_rate))
    updated_ids: list[int] = []
    for cid in payload.customer_ids:
        cust = db.get(Customer, cid)
        if cust is None:
            continue
        set_customer_fee_for_month(
            db,
            cid,
            payload.month,
            rate_dec,
            updated_by="ui",
        )
        if payload.also_update_default:
            cust.fee_rate = rate_dec
            db.add(cust)
        updated_ids.append(cid)
    if payload.also_update_default and updated_ids:
        db.commit()
    return {
        "updated_count": len(updated_ids),
        "customer_ids": updated_ids,
        "month": payload.month,
        "fee_rate": str(rate_dec),
        "also_update_default": payload.also_update_default,
    }


@router.put("/customers/{customer_id}/monthly-fee", dependencies=[Depends(get_current_staff)])
def update_customer_monthly_fee_endpoint(
    customer_id: int,
    payload: MonthlyFeeUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from decimal import Decimal
    from app.services.app_settings import set_customer_fee_for_month

    cust = db.get(Customer, customer_id)
    if cust is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng")
    saved = set_customer_fee_for_month(
        db,
        customer_id,
        payload.month,
        Decimal(str(payload.fee_rate)),
        updated_by="ui",
    )
    return {"customer_id": customer_id, "month": payload.month, "fee_rate": str(saved)}


@router.get("/dashboard/operations-overview", dependencies=[Depends(get_current_staff)])
def dashboard_operations_overview(db: Session = Depends(get_db)) -> dict[str, Any]:
    return operations_service.operations_overview(db)


@router.get("/dashboard/operations-overview/{metric}", dependencies=[Depends(get_current_staff)])
def dashboard_operations_list(metric: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return operations_service.operations_list(db, metric)
    except KeyError:
        raise HTTPException(404, "Chỉ số không tồn tại")


@router.get("/dashboard/treasury-summary", dependencies=[Depends(get_current_staff)])
def dashboard_treasury_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Tổng quan nguồn vốn & ngân quỹ hợp nhất (TRON USDT + Binance USDT + PingPong Balances & VCC)."""
    return treasury_service.get_treasury_summary(db)


@router.get("/dashboard/campaigns", dependencies=[Depends(get_current_staff)])
def dashboard_campaigns(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return dashboard_service.campaign_rows(db)


@router.get("/dashboard/accounts")
def dashboard_accounts(
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = dashboard_service.account_rows(db)
    scope = resolve_staff_scope(db, current_staff)
    if scope["is_admin"]:
        return rows
    allowed = set(scope["customer_ids"])
    return [
        {**row, "purchase_cost": None,
         "assignment_history": [entry for entry in row["assignment_history"] if entry["customer_id"] in allowed]}
        for row in rows if row.get("customer_id") in allowed
    ]


@router.get("/dashboard/system", dependencies=[Depends(get_current_staff)])
def dashboard_system(db: Session = Depends(get_db)) -> dict[str, Any]:
    return dashboard_service.system_rows(db)


# --- danh sách tham chiếu cho form gắn account ---


@router.get("/customers")
def list_customers(
    month: Optional[str] = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    telegram_linked: Optional[bool] = Query(
        None,
        description="Lọc trạng thái Telegram: true=đã liên kết, false=chưa liên kết, bỏ trống=tất cả",
    ),
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.models.customer import customer_has_telegram_link, parse_extra_telegram_contacts
    from app.services.app_settings import get_customer_fee_for_month
    from app.services.spend_reconciliation import get_spend_recon_cache

    scope = resolve_staff_scope(db, current_staff)
    customer_query = select(Customer).order_by(Customer.name)
    if not scope["is_admin"]:
        if not scope["customer_ids"]:
            return []
        customer_query = customer_query.where(Customer.id.in_(scope["customer_ids"]))

    target_month = month or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
    approvals: dict[int, str] = {}
    for approval in db.scalars(select(Approval).where(
        Approval.entity_type == "CUSTOMER_SHEET_SCHEDULE",
    ).order_by(Approval.id.desc())).all():
        if approval.entity_id.isdigit():
            approvals.setdefault(int(approval.entity_id), approval.status)
    recon_cache = get_spend_recon_cache(db, month=target_month)
    for cached in recon_cache.values():
        if cached.get("source_version") != 2:
            # Older caches may have substituted an internal Sheet for the report.
            for key in ("sheet_spend", "sheet_spend_vnd", "spend_discrepancy", "net_discrepancy_vnd", "abs_discrepancy", "abs_discrepancy_vnd"):
                cached[key] = None
            cached["sheet_error"] = "Cần đối soát lại để xác minh nguồn Sheet báo cáo."
            cached["discrepancy_status"] = "NO_DATA"
    customers = db.execute(customer_query).scalars().all()
    # Lọc trạng thái liên kết Telegram (dùng chung logic chat_id chính + liên hệ phụ hợp lệ).
    if telegram_linked is not None:
        customers = [c for c in customers if customer_has_telegram_link(c) is telegram_linked]
    from app.services.customer_campaign_spend import refresh_shared_meta_cache, split_customer_ids
    shared_customers = split_customer_ids(db, [c.id for c in customers])
    for customer in customers:
        if customer.id in shared_customers:
            recon_cache[customer.id] = refresh_shared_meta_cache(db, customer, target_month, recon_cache.get(customer.id) or {})
    return [
        {"id": c.id, "name": c.name, "recon_mode": c.recon_mode, "fee_rate": str(c.fee_rate),
         "monthly_fee_rate": str(get_customer_fee_for_month(db, c.id, target_month, c.fee_rate)),
         "telegram_chat_id": c.telegram_chat_id, "telegram_username": c.telegram_username,
         "telegram_linked": customer_has_telegram_link(c),
         "extra_telegram_contacts": parse_extra_telegram_contacts(c.extra_telegram_contacts_json),
         "allow_bot_inbox": bool(c.allow_bot_inbox),
         "sheet_url": c.sheet_url, "sheet_tab_name": c.sheet_tab_name, "sync_time": c.sync_time,
         "internal_sheet_url": c.internal_sheet_url,
         "internal_sheet_tab_name": c.internal_sheet_tab_name,
         "public_sheet_url": c.public_sheet_url,
         "discrepancy_month": (recon_cache.get(c.id) or {}).get("discrepancy_month") or target_month,
         "sheet_spend": (recon_cache.get(c.id) or {}).get("sheet_spend"),
         "sheet_spend_vnd": (recon_cache.get(c.id) or {}).get("sheet_spend_vnd") or (recon_cache.get(c.id) or {}).get("sheet_spend"),
         "meta_spend": (recon_cache.get(c.id) or {}).get("meta_spend"),
         "meta_spend_vnd": (recon_cache.get(c.id) or {}).get("meta_spend_vnd") or (recon_cache.get(c.id) or {}).get("meta_spend"),
         "spend_discrepancy": (recon_cache.get(c.id) or {}).get("spend_discrepancy"),
         "net_discrepancy_vnd": (recon_cache.get(c.id) or {}).get("net_discrepancy_vnd") or (recon_cache.get(c.id) or {}).get("spend_discrepancy"),
         "abs_discrepancy": (recon_cache.get(c.id) or {}).get("abs_discrepancy"),
         "abs_discrepancy_vnd": (recon_cache.get(c.id) or {}).get("abs_discrepancy_vnd") or (recon_cache.get(c.id) or {}).get("abs_discrepancy"),
         "discrepancy_status": (recon_cache.get(c.id) or {}).get("discrepancy_status") or "NO_DATA",
         "sheet_error": (recon_cache.get(c.id) or {}).get("sheet_error"),
         "internal_sheet_spend_vnd": (recon_cache.get(c.id) or {}).get("internal_sheet_spend_vnd"),
         "internal_sheet_error": (recon_cache.get(c.id) or {}).get("internal_sheet_error"),
         "internal_sheet_status": (recon_cache.get(c.id) or {}).get("internal_sheet_status") or "NOT_RECONCILED",
         "meta_error": (recon_cache.get(c.id) or {}).get("meta_error"),
         "crm_account_count": (recon_cache.get(c.id) or {}).get("crm_account_count"),
         "sheet_account_count": (recon_cache.get(c.id) or {}).get("sheet_account_count"),
         "mismatched_accounts_count": (recon_cache.get(c.id) or {}).get("mismatched_accounts_count") or 0,
         "discrepancy_summary": (recon_cache.get(c.id) or {}).get("discrepancy_summary"),
         "sheet_sync_approval_status": approvals.get(c.id), "is_active": c.is_active,
         "daily_report_paused": bool(c.daily_report_paused)}
        for c in customers
    ]


@router.get("/ad-accounts", dependencies=[Depends(get_current_staff)])
def list_ad_accounts(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [
        {
            "id": a.id,
            "meta_ad_account_id": a.meta_ad_account_id,
            "name": a.name,
            "status": a.status,
            "allow_violated_accounts": a.allow_violated_accounts,
        }
        for a in db.execute(select(AdAccount).order_by(AdAccount.id)).scalars().all()
    ]


# --- quản lý tài khoản (ghi DB nội bộ, có audit) ---


class CustomerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    telegram_chat_id: Optional[str] = Field(None, max_length=64)
    telegram_username: Optional[str] = Field(None, max_length=64)
    extra_telegram_contacts: Optional[list[dict[str, str]]] = None
    fee_rate: Decimal = Field(Decimal("0.04"), ge=0, le=1, max_digits=6, decimal_places=4)
    sheet_url: Optional[str] = Field(None, max_length=1024)
    sheet_tab_name: Optional[str] = Field(None, max_length=255)
    internal_sheet_url: Optional[str] = Field(None, max_length=1024)
    internal_sheet_tab_name: Optional[str] = Field(None, max_length=255)
    public_sheet_url: Optional[str] = Field(None, max_length=1024)
    sync_time: Optional[str] = Field(None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    allow_bot_inbox: Optional[bool] = None

    @field_validator("sheet_url")
    @classmethod
    def validate_sheet_url(cls, value: Optional[str]) -> Optional[str]:
        clean = (value or "").strip()
        if not clean:
            return None
        parse_spreadsheet_url(clean)
        return clean


class CustomerAccountSet(BaseModel):
    act_ids: list[str] = Field(default_factory=list, max_length=1000)


class SheetSyncApprovalRequest(BaseModel):
    actor: str = Field("owner", min_length=1, max_length=64)


class BudgetAlertThresholdUpdate(BaseModel):
    threshold_vnd: Optional[Decimal] = Field(..., ge=0, max_digits=18, decimal_places=2)


class BotInboxUpdate(BaseModel):
    allow_bot_inbox: bool


class BotInboxBulkUpdate(BaseModel):
    enabled_customer_ids: list[int] = Field(default_factory=list, max_length=2000)


class ReconcileBackupRequest(BaseModel):
    dry_run: bool = False
    period: Optional[str] = Field(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


@router.post("/customers/{customer_id}/reconcile-and-backup", dependencies=[Depends(require_local_admin_or_owner)])
def reconcile_and_backup_customer_endpoint(
    customer_id: int,
    payload: Optional[ReconcileBackupRequest] = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Đối soát chi tiêu Sheet khách ↔ Meta CRM và backup sang Sheet Nội bộ (giữ nguyên ô công thức '=')."""
    from app.services.spend_reconciliation import backup_customer_spend_to_internal_sheet

    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng")
    req = payload or ReconcileBackupRequest()
    res = backup_customer_spend_to_internal_sheet(
        db,
        customer_ids=[customer_id],
        period=req.period,
        dry_run=req.dry_run,
        actor="customer_detail_reconcile",
    )
    db.commit()
    item = res["results"][0] if res["results"] else None
    return {**res, "item": item}


class ReconcileMonthRequest(BaseModel):
    month: Optional[str] = Field(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")


@router.post("/customers/reconcile-month", dependencies=[Depends(require_local_admin_or_owner)])
def reconcile_all_customers_for_month(
    payload: Optional[ReconcileMonthRequest] = None,
    month: Optional[str] = Query(None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Đối soát chi tiêu Sheet khách ↔ Meta CRM cho toàn bộ khách hàng theo tháng YYYY-MM."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.services.spend_reconciliation import reconcile_customers_for_month

    target_month = (payload.month if payload else None) or month or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
    # Lấy số tháng để diễn giải lý do thiếu tab (VD "T12").
    month_num = int(target_month.split("-", 1)[1])
    customers = db.scalars(select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.id)).all()
    mismatch_count = 0
    matched_count = 0
    no_data_count = 0
    # Thu thập lý do từng khách không đọc được chi tiêu báo cáo, thay vì nuốt lỗi và giữ 0 đ.
    problems: list[dict[str, Any]] = []
    results = reconcile_customers_for_month(db, customers, target_month)
    for c, res in zip(customers, results):
        st = res.get("discrepancy_status")
        if st == "MISMATCH":
            mismatch_count += 1
        elif st == "MATCHED":
            matched_count += 1
        else:
            no_data_count += 1
        # NO_DATA nghĩa là chi tiêu báo cáo (Sheet khách) không đọc được -> nêu rõ lý do.
        sheet_error = res.get("sheet_error")
        has_sheet_link = bool((c.public_sheet_url or "").strip() or (c.sheet_url or "").strip())
        reason: Optional[str] = None
        if sheet_error:
            reason = f"Lỗi đọc Google Sheet: {sheet_error}"
        elif st == "NO_DATA":
            if not has_sheet_link:
                reason = "Chưa gắn link Sheet báo cáo (Khách xem)."
            else:
                reason = (
                    f"Không tìm thấy tab tháng T{month_num:02d} khớp tên khách trên Google Sheet, "
                    "hoặc tab thiếu cột/ô tổng chi tiêu."
                )
        extra_errors = [res.get("meta_error")]
        if res.get("internal_sheet_error"):
            extra_errors.append(f"Sheet nội bộ: {res['internal_sheet_error']}")
        reason = " ".join(str(item) for item in [reason, *extra_errors] if item) or None
        if reason:
            problems.append({
                "customer_id": c.id,
                "name": c.name,
                "status": st,
                "sheet_source": res.get("sheet_source"),
                "reason": reason,
            })
    db.commit()
    return {
        "month": target_month,
        "total_customers": len(customers),
        "matched_count": matched_count,
        "mismatch_count": mismatch_count,
        "no_data_count": no_data_count,
        "problems": problems,
        "results": results,
    }


@router.post("/customers/sync-internal-sheet-links", dependencies=[Depends(require_local_admin_or_owner)])
def sync_customers_internal_sheet_links(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Tự động khớp các tab đang hiện trên Sheet Nội bộ và gắn Link Sheet Nội bộ (#gid=...) cho toàn bộ khách hàng."""
    from app.services.customer_sheets import sync_internal_sheet_links

    res = sync_internal_sheet_links(db)
    db.commit()
    return res


@router.put("/customers/bot-inbox/bulk", dependencies=[Depends(require_local_admin_or_owner)])
def update_customers_bot_inbox_bulk(
    payload: BotInboxBulkUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enabled_set = set(payload.enabled_customer_ids)
    active_customers = db.scalars(select(Customer).where(Customer.is_active.is_(True))).all()
    for cust in active_customers:
        cust.allow_bot_inbox = cust.id in enabled_set
    db.commit()
    return {
        "ok": True,
        "enabled_count": sum(1 for c in active_customers if c.allow_bot_inbox),
        "total_active": len(active_customers),
        "enabled_customer_ids": [c.id for c in active_customers if c.allow_bot_inbox],
    }


@router.patch("/customers/{customer_id}/bot-inbox", dependencies=[Depends(require_local_admin_or_owner)])
def update_customer_bot_inbox(
    customer_id: int,
    payload: BotInboxUpdate,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cust = db.get(Customer, customer_id)
    if cust is None:
        raise HTTPException(404, "Không tìm thấy khách hàng")
    cust.allow_bot_inbox = bool(payload.allow_bot_inbox)
    db.commit()
    return {"customer_id": cust.id, "allow_bot_inbox": bool(cust.allow_bot_inbox)}


@router.patch("/customers/{customer_id}/budget-alert", dependencies=[Depends(get_current_staff)])
def update_budget_alert(customer_id: int, payload: BudgetAlertThresholdUpdate,
                        db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        customer = account_service.set_budget_alert_threshold(db, customer_id, payload.threshold_vnd)
        db.commit()
    except account_service.AccountError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"customer_id": customer.id, "threshold_vnd": str(customer.budget_alert_threshold_vnd)
            if customer.budget_alert_threshold_vnd is not None else None}


class AdAccountCreate(BaseModel):
    meta_ad_account_id: str
    name: str = ""
    timezone_name: str = "UTC"
    business_manager_id: Optional[str] = None


@router.post("/customers", dependencies=[Depends(require_local_admin_or_owner)])
def create_customer(payload: CustomerCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        from app.models.customer import serialize_extra_telegram_contacts

        customer = account_service.create_customer(
            db, payload.name, telegram_chat_id=payload.telegram_chat_id,
            telegram_username=(payload.telegram_username or "").strip().lstrip("@") or None,
            fee_rate=payload.fee_rate, sheet_url=payload.sheet_url,
            sheet_tab_name=payload.sheet_tab_name, sync_time=payload.sync_time,
        )
        if payload.extra_telegram_contacts is not None:
            customer.extra_telegram_contacts_json = serialize_extra_telegram_contacts(payload.extra_telegram_contacts)
        db.commit()
    except account_service.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "CREATED", "customer_id": customer.id, "name": customer.name}


@router.patch("/customers/{customer_id}", dependencies=[Depends(require_local_admin_or_owner)])
@router.put("/customers/{customer_id}", dependencies=[Depends(require_local_admin_or_owner)])
def update_customer(customer_id: int, payload: CustomerCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        customer = account_service.update_customer_profile(db, customer_id, payload.name, payload.telegram_chat_id,
                                                            payload.telegram_username, payload.fee_rate,
                                                            payload.sheet_url, payload.sheet_tab_name, payload.sync_time)
        if payload.allow_bot_inbox is not None:
            customer.allow_bot_inbox = bool(payload.allow_bot_inbox)
        if "extra_telegram_contacts" in payload.model_fields_set:
            from app.models.customer import serialize_extra_telegram_contacts

            customer.extra_telegram_contacts_json = serialize_extra_telegram_contacts(payload.extra_telegram_contacts)
        if "internal_sheet_url" in payload.model_fields_set:
            customer.internal_sheet_url = (payload.internal_sheet_url or "").strip() or None
        if "internal_sheet_tab_name" in payload.model_fields_set:
            customer.internal_sheet_tab_name = (payload.internal_sheet_tab_name or "").strip() or None
        if "public_sheet_url" in payload.model_fields_set:
            clean_pub = (payload.public_sheet_url or "").strip() or None
            customer.public_sheet_url = clean_pub
            if clean_pub:
                customer.public_sheet_url_source = "MANUAL"
        db.commit()
    except account_service.AccountError as exc:
        raise HTTPException(400, detail=str(exc)) from exc
    return {"status": "UPDATED", "customer_id": customer.id, "name": customer.name}


def _customer_admin_actor(staff: Optional[StaffUser] = Depends(get_optional_current_staff)) -> str:
    return staff.username[:64] if staff is not None else "admin"


@router.delete("/customers/{customer_id}", dependencies=[Depends(require_local_admin_or_owner)])
def delete_customer(
    customer_id: int,
    permanent: bool = Query(False, description="true = xóa hẳn khách rác đã vô hiệu hóa; mặc định chỉ vô hiệu hóa"),
    reason: str = Query("", max_length=500, description="Bắt buộc khi permanent=true, lưu vào nhật ký"),
    actor: str = Depends(_customer_admin_actor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if permanent:
        if not reason.strip():
            raise HTTPException(status_code=422, detail="Cần nhập lý do xóa vĩnh viễn.")
        return _change_customer(db, lambda: {
            "status": "DELETED",
            **customer_deletion.permanently_delete_customer(db, customer_id, actor=actor, reason=reason.strip()),
        })
    try:
        customer = account_service.deactivate_customer(db, customer_id, actor=actor)
        db.commit()
    except account_service.AccountError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "DEACTIVATED", "customer_id": customer.id, "is_active": customer.is_active}


def _change_customer(db: Session, change: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Khóa ghi, chạy và commit một lần; lỗi nào cũng rollback toàn bộ."""
    try:
        _lock_sqlite_assignments(db)
        result = change()
        db.commit()
        return result
    except customer_deletion.CustomerNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except customer_deletion.CustomerConflict as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Khách vừa phát sinh dữ liệu mới; tải lại trước khi thử.") from exc
    except OperationalError as exc:
        db.rollback()
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        raise HTTPException(status_code=409, detail="Dữ liệu đang được cập nhật; tải lại và thử lại.") from exc
    except Exception:
        db.rollback()
        raise


class DailyReportPausedUpdate(BaseModel):
    paused: bool = Field(..., strict=True)


@router.patch("/customers/{customer_id}/daily-report-paused", dependencies=[Depends(require_local_admin_or_owner)])
def update_customer_daily_report_paused(customer_id: int, payload: DailyReportPausedUpdate, db: Session = Depends(get_db),
                                        actor: str = Depends(_customer_admin_actor)) -> dict[str, Any]:
    """D-131: tạm ngưng/bật lại báo cáo ngày của một khách (không ảnh hưởng hồ sơ, TKQC hay các loại tin khác)."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(404, "Không tìm thấy khách hàng")
    if customer.daily_report_paused != payload.paused:
        customer.daily_report_paused = payload.paused
        db.add(AuditLog(actor=actor, action="customer_daily_report_paused" if payload.paused else "customer_daily_report_resumed",
                        entity_type="customer", entity_id=str(customer_id), detail={"paused": payload.paused}))
        db.commit()
    return {"customer_id": customer.id, "daily_report_paused": customer.daily_report_paused}


@router.post("/customers/{customer_id}/restore", dependencies=[Depends(require_local_admin_or_owner)])
def restore_customer(customer_id: int, actor: str = Depends(_customer_admin_actor),
                     db: Session = Depends(get_db)) -> dict[str, Any]:
    def change() -> dict[str, Any]:
        customer = customer_deletion.restore_customer(db, customer_id, actor=actor)
        return {"status": "RESTORED", "customer_id": customer.id, "is_active": customer.is_active}

    return _change_customer(db, change)


class SheetC4SyncRequest(BaseModel):
    force_act_ids: list[str] = Field(default_factory=list, max_length=200)


@router.post("/customers/{customer_id}/sync-ad-accounts-from-sheet", dependencies=[Depends(require_local_admin_or_owner)])
def sync_customer_accounts_from_sheet(
    customer_id: int,
    payload: Optional[SheetC4SyncRequest] = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    customer = db.get(Customer, customer_id)
    if customer is None or not customer.is_active:
        raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng đang hoạt động")
    from app.services.customer_sheets import sync_customer_ad_accounts_from_sheets

    res = sync_customer_ad_accounts_from_sheets(
        db,
        customer_id=customer_id,
        force_act_ids=payload.force_act_ids if payload else None,
    )
    db.commit()
    return res


@router.put("/customers/{customer_id}/ad-accounts", dependencies=[Depends(require_local_admin_or_owner)])
def replace_customer_accounts(customer_id: int, payload: CustomerAccountSet,
                              db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        accounts = account_service.set_customer_synced_accounts(db, customer_id, payload.act_ids)
        db.commit()
    except account_service.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "UPDATED", "customer_id": customer_id, "act_ids": [a.act_id for a in accounts]}


@router.post("/customers/{customer_id}/sheet-sync/approve", dependencies=[Depends(require_local_admin_or_owner)])
def approve_customer_sheet_sync(customer_id: int, payload: SheetSyncApprovalRequest,
                                db: Session = Depends(get_db)) -> dict[str, Any]:
    customer = db.get(Customer, customer_id)
    if customer is None or not customer.is_active:
        raise HTTPException(status_code=404, detail="Không tìm thấy khách hàng đang hoạt động")
    if not (customer.sheet_url and customer.sheet_tab_name and customer.sync_time):
        raise HTTPException(status_code=400, detail="Chưa đủ URL, tên tab và giờ đồng bộ Google Sheets")
    approval = db.scalar(select(Approval).where(
        Approval.entity_type == "CUSTOMER_SHEET_SCHEDULE",
        Approval.entity_id == str(customer_id),
        Approval.status == "PENDING",
    ).order_by(Approval.id.desc()))
    if approval is None:
        approval = Approval(
            entity_type="CUSTOMER_SHEET_SCHEDULE",
            entity_id=str(customer_id),
            status="PENDING",
            requested_by=payload.actor,
        )
        db.add(approval)
        db.flush()
    approval.status = "APPROVED"
    approval.approved_by = payload.actor
    approval.approved_at = datetime.now().astimezone()
    db.add(AuditLog(
        actor=payload.actor,
        action="customer_sheet_schedule_approved",
        entity_type="customer",
        entity_id=str(customer_id),
        detail={"sheet_tab_name": customer.sheet_tab_name, "sync_time": customer.sync_time},
    ))
    db.commit()
    return {"status": "APPROVED", "customer_id": customer_id}


@router.post("/ad-accounts", dependencies=[Depends(get_current_staff)])
def create_ad_account(payload: AdAccountCreate, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        account = account_service.create_ad_account(
            db,
            payload.meta_ad_account_id,
            name=payload.name,
            business_manager_id=payload.business_manager_id,
            timezone_name=payload.timezone_name,
        )
        db.commit()
    except account_service.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "status": "CREATED",
        "account_id": account.id,
        "meta_ad_account_id": account.meta_ad_account_id,
        "account_status": account.status,
    }


class AssignRequest(BaseModel):
    customer_id: int
    ad_account_id: int
    valid_from: Optional[datetime] = None


@router.post("/accounts/assign", dependencies=[Depends(get_current_staff)])
def assign_account(payload: AssignRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        _lock_sqlite_assignments(db)
        assignment = account_service.assign_account(
            db, payload.customer_id, payload.ad_account_id, valid_from=payload.valid_from
        )
        db.commit()
    except account_service.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Account đã được phân công; tải lại trước khi thử.") from exc
    except OperationalError as exc:
        db.rollback()
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        raise HTTPException(status_code=409, detail="Tài khoản đang được cập nhật; tải lại và thử lại.") from exc
    return {"status": "ASSIGNED", "assignment_id": assignment.id}


class TransferRequest(BaseModel):
    ad_account_id: int
    customer_id: int
    expected_assignment_id: int


@router.post("/accounts/transfer", dependencies=[Depends(get_current_staff)])
def transfer_account(payload: TransferRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        _lock_sqlite_assignments(db)
        assignment = account_service.transfer_account(
            db, payload.ad_account_id, payload.customer_id, payload.expected_assignment_id)
        db.commit()
    except account_service.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Phân công xung đột; tải lại trước khi chuyển.") from exc
    except OperationalError as exc:
        db.rollback()
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        raise HTTPException(status_code=409, detail="Tài khoản đang được cập nhật; tải lại và thử lại.") from exc
    return {"status": "TRANSFERRED", "assignment_id": assignment.id,
            "valid_from": assignment.valid_from.isoformat()}


class ReplaceRequest(BaseModel):
    old_account_id: int
    new_meta_ad_account_id: str
    new_name: str = ""
    new_timezone_name: str = "UTC"
    new_business_manager_id: Optional[str] = None


@router.post("/accounts/replace", dependencies=[Depends(get_current_staff)])
def replace_restricted_account(payload: ReplaceRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        _lock_sqlite_assignments(db)
        new_account = account_service.replace_account(
            db,
            payload.old_account_id,
            payload.new_meta_ad_account_id,
            new_name=payload.new_name,
            new_timezone_name=payload.new_timezone_name,
            new_business_manager_id=payload.new_business_manager_id,
        )
        db.commit()
    except account_service.AccountError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Account mới đã được phân công; tải lại và rà soát.") from exc
    except OperationalError as exc:
        db.rollback()
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        raise HTTPException(status_code=409, detail="Tài khoản đang được cập nhật; tải lại và thử lại.") from exc
    return {"status": "REPLACED", "new_account_id": new_account.id}


class PurchaseCostRequest(BaseModel):
    cost: Decimal = Field(gt=-1, description="Chi phí mua tài khoản")


@router.post("/accounts/{account_id}/purchase-cost", dependencies=[Depends(get_current_staff)])
def set_purchase_cost(account_id: int, payload: PurchaseCostRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        account = account_service.set_purchase_cost(db, account_id, payload.cost)
        db.commit()
    except InvalidOperation:
        raise HTTPException(status_code=400, detail="Chi phí mua không hợp lệ")
    except account_service.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "OK", "account_id": account.id, "purchase_cost": str(account.purchase_cost)}


class RestrictedRequest(BaseModel):
    note: Optional[str] = None


@router.post("/accounts/{account_id}/restrict", dependencies=[Depends(get_current_staff)])
def restrict_account(account_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        account = account_service.restrict_account(db, account_id)
        db.commit()
    except account_service.AccountError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "RESTRICTED", "account_id": account.id}
