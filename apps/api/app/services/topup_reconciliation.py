"""Đối chiếu số dư Sheet của khách với chi tiêu Meta hôm nay, cho "Nhắc nạp tiền".

- Số dư Sheet: tab_source_totals.current_balance.value (ô L tổng = J1 + K1 − H1, D-047; H1 đã gồm phí).
- Chi tiêu hôm nay: SpendSnapshot VERIFIED nguồn META_API_DATED của từng TKQC đã gán (không dùng cache spend_today).
- Quy đổi và phí (D-043): chi tiêu VND = chi tiêu gốc × tỷ giá tháng; phí = chi tiêu VND × mức phí của TKQC/khách.
- Chống trừ trùng: phần Sheet đã ghi cho hôm nay (cột tổng chi VND) đã nằm trong số dư nên được trừ ra.

Dữ liệu thiếu không bao giờ bị coi là 0: giá trị là None kèm lý do. Khi thiếu một phần chi tiêu Meta,
số còn lại chỉ là cận trên; vẫn kết luận âm nếu cận trên đã âm, ngược lại is_negative = None.
"""
from __future__ import annotations

import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from types import SimpleNamespace
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import SheetsAuthError, sheets_read_batch
from app.models.app_setting import AppSetting
from app.models.campaign import Campaign
from app.models.customer import Customer, DEFAULT_FEE_RATE
from app.models.spend import DATA_VERIFIED, SOURCE_META_API_DATED, SpendSnapshot
from app.models.via import SyncedAdAccount
from app.services import app_settings, customer_sheets
from app.services.daily_customer_report import linked_snapshot_tab

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
CENT = Decimal("0.01")
ZERO = Decimal("0")
SHEET_WORKERS = 4  # giữ thấp vì Google Sheets giới hạn số lần đọc mỗi phút
SHEET_DEADLINE_SECONDS = 45

AUTH_ERROR = "Lỗi quyền Service Account (chưa share file Sheet)"
READ_ERROR = "Không đọc được Sheet của khách."
TIMEOUT_ERROR = "Quá thời gian đọc Sheet. Hãy tải lại."
NO_SHEET_ERROR = "Khách chưa liên kết Sheet."
NO_BALANCE_ERROR = "Sheet chưa có số dư tổng (current_balance)."


def _money(value: Optional[Decimal]) -> Optional[str]:
    return None if value is None else format(value.quantize(CENT, rounding=ROUND_HALF_UP), "f")


def _decimal(raw: Any) -> Optional[Decimal]:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = Decimal(str(raw).strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


# ---------------------------------------------------------------- Sheet

def read_sheet_figures(tab: Optional[dict[str, Any]], today_iso: str) -> dict[str, Any]:
    """Số dư tổng và phần đã ghi cho hôm nay. Hàm thuần."""
    result: dict[str, Any] = {"balance": None, "recorded_today": ZERO, "error": None, "warnings": []}
    if not tab:
        result["error"] = READ_ERROR
        return result
    totals = tab.get("tab_source_totals") or {}
    result["balance"] = _decimal((totals.get("current_balance") or {}).get("value"))
    if result["balance"] is None:
        result["error"] = NO_BALANCE_ERROR
        return result
    for day in tab.get("daily") or []:
        if day.get("business_date") != today_iso:
            continue
        billed = _decimal((day.get("billing_by_currency") or {}).get("VND"))
        if billed is not None:
            result["recorded_today"] += max(billed, ZERO)
        elif day.get("spend_vnd") is not None or day.get("spend_by_currency"):
            result["warnings"].append(
                "Sheet có dòng hôm nay nhưng chưa có tổng chi VND; số còn lại có thể bị trừ trùng."
            )
    return result


def _sheet_error(exc: Exception) -> str:
    return AUTH_ERROR if isinstance(exc, SheetsAuthError) else READ_ERROR


def _read_direct(target: SimpleNamespace, period: str, today_iso: str) -> dict[str, Any]:
    try:
        tab = customer_sheets.read_customer_direct_sheet_tab(target, period=period).get("tab")
        return read_sheet_figures(tab, today_iso)
    except Exception as exc:  # noqa: BLE001 - một khách lỗi không được làm hỏng cả danh sách
        logger.warning("Không đọc được Sheet khách %s: %s", target.id, type(exc).__name__)
        return {"balance": None, "recorded_today": ZERO, "error": _sheet_error(exc), "warnings": []}


def _sheet_figures(db: Session, customers: list[Customer], now: datetime) -> dict[int, dict[str, Any]]:
    now_vn = now.astimezone(VN_TZ)
    period, today_iso = now_vn.strftime("%Y-%m"), now_vn.date().isoformat()
    results: dict[int, dict[str, Any]] = {}
    direct: list[SimpleNamespace] = []
    for c in customers:
        if (c.public_sheet_url or c.sheet_url or "").strip():
            # Bản sao thuần dữ liệu: không đưa đối tượng ORM sang luồng khác.
            direct.append(SimpleNamespace(id=c.id, name=c.name, public_sheet_url=c.public_sheet_url,
                                          sheet_url=c.sheet_url, sheet_tab_name=c.sheet_tab_name))
            continue
        tab = linked_snapshot_tab(db, c.id, period)
        results[c.id] = read_sheet_figures(tab, today_iso)
        if tab is None:
            results[c.id]["error"] = NO_SHEET_ERROR
    if not direct:
        return results
    with sheets_read_batch():
        # Nạp trước theo workbook (1 request metadata + request gộp nhiều tab) trước khi các luồng đọc từ cache.
        customer_sheets.prefetch_direct_sheet_tabs(direct, period=period)
        pool = ThreadPoolExecutor(max_workers=SHEET_WORKERS)
        try:
            # Mỗi luồng cần ngữ cảnh riêng (ContextVar) để dùng chung cache của lượt này.
            futures = {pool.submit(contextvars.copy_context().run, _read_direct, target, period, today_iso): target.id
                       for target in direct}
            done, pending = wait(futures, timeout=SHEET_DEADLINE_SECONDS)
            for future in done:
                results[futures[future]] = future.result()
            for future in pending:
                results[futures[future]] = {"balance": None, "recorded_today": ZERO, "error": TIMEOUT_ERROR,
                                            "warnings": []}
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    return results


# ---------------------------------------------------------------- Meta

def _configured_currencies(db: Session, month: str) -> set[str]:
    """Tỷ giá Admin đã nhập (phân biệt với tỷ giá mặc định trong mã)."""
    found = set(app_settings._load_monthly_dict(db, app_settings.FX_RATES_BY_MONTH_KEY).get(month) or {})
    row = db.get(AppSetting, app_settings.GLOBAL_FX_RATES_KEY)
    if row is not None and row.encrypted_value:
        try:
            import json

            found |= set(json.loads(app_settings._decrypt(row.encrypted_value)))
        except Exception:  # noqa: BLE001
            pass
    return {str(code).upper() for code in found}


def _today_snapshots(db: Session, accounts: list[SyncedAdAccount], today_iso: str) -> dict[tuple[str, int], SpendSnapshot]:
    """{(act_id thuần, customer_id): snapshot mới nhất của đúng ngày hôm nay}."""
    keys = {f"daily_sync_{_clean_act(a)}_{today_iso}": _clean_act(a) for a in accounts}
    if not keys:
        return {}
    rows = db.execute(
        select(Campaign.meta_campaign_id, Campaign.customer_id, SpendSnapshot)
        .join(SpendSnapshot, SpendSnapshot.campaign_id == Campaign.id)
        .where(
            Campaign.meta_campaign_id.in_(list(keys)),
            SpendSnapshot.data_status == DATA_VERIFIED,
            SpendSnapshot.source == SOURCE_META_API_DATED,
        )
        .order_by(SpendSnapshot.snapshot_at, SpendSnapshot.id)
    ).all()
    return {(keys[camp_id], customer_id): snapshot for camp_id, customer_id, snapshot in rows}


def _clean_act(account: SyncedAdAccount) -> str:
    return str(account.act_id or "").replace("act_", "").strip()


def _meta_figures(db: Session, customers: list[Customer], now: datetime) -> dict[int, dict[str, Any]]:
    today = now.astimezone(VN_TZ).date()
    month = today.strftime("%Y-%m")
    by_customer: dict[int, list[SyncedAdAccount]] = {c.id: [] for c in customers}
    from app.services.customer_campaign_spend import scoped_account_pairs
    for account, customer in scoped_account_pairs(db, set(by_customer)):
        by_customer[customer.id].append(account)
    snapshots = _today_snapshots(db, [a for rows in by_customer.values() for a in rows], today.isoformat())
    rates = app_settings.get_fx_rates_for_month(db, month)
    configured = _configured_currencies(db, month)
    return {
        c.id: _customer_meta(db, c, by_customer[c.id], snapshots, month, rates, configured, today=today)
        for c in customers
    }


def _customer_meta(
    db: Session, customer: Customer, accounts: list[SyncedAdAccount],
    snapshots: dict[tuple[str, int], SpendSnapshot], month: str, rates: dict[str, float], configured: set[str], *, today,
) -> dict[str, Any]:
    result: dict[str, Any] = {"spend": None, "fee": None, "by_currency": {}, "error": None, "warnings": [],
                              "synced_at": None}
    if not accounts:
        result["error"] = "Khách chưa được gán tài khoản quảng cáo nên không có chi tiêu Meta."
        return result
    default_fee = app_settings.get_customer_fee_for_month(
        db, customer.id, month, customer.fee_rate if customer.fee_rate is not None else DEFAULT_FEE_RATE)
    spend, fee, counted = ZERO, ZERO, 0
    unsynced, inactive, no_rate, stamps = 0, 0, set(), []
    by_currency: dict[str, Decimal] = {}
    for account in accounts:
        from app.services.customer_campaign_spend import uses_campaign_spend, customer_campaign_spend
        if uses_campaign_spend(db, account):
            split = customer_campaign_spend(db, account, customer.id, today, today)
            if not split.complete or split.unassigned:
                unsynced += 1
                continue
            counted += 1
            if split.as_of:
                stamps.append(split.as_of if split.as_of.tzinfo else split.as_of.replace(tzinfo=timezone.utc))
            for currency, native in split.by_currency.items():
                by_currency[currency] = by_currency.get(currency, ZERO) + native
                rate = Decimal("1") if currency == "VND" else _decimal(rates.get(currency))
                if rate is None or rate <= 0:
                    no_rate.add(currency)
                    continue
                amount = native * rate
                spend += amount
                fee += amount * default_fee
            continue
        snapshot = snapshots.get((_clean_act(account), customer.id))
        if snapshot is None:
            if (account.status_dot or "").upper() == "LIVE" or account.account_status == 1:
                unsynced += 1
            else:
                inactive += 1
            continue
        native = Decimal(snapshot.spend_amount)
        currency = (snapshot.currency or account.currency or "").upper()
        by_currency[currency] = by_currency.get(currency, ZERO) + native
        if currency == "VND":
            rate = Decimal("1")
        else:
            rate = _decimal(rates.get(currency))
            if rate is None or rate <= 0:
                if native != 0:
                    no_rate.add(currency or "?")
                    continue
                rate = Decimal("1")
            elif native != 0 and currency not in configured:
                result["warnings"].append(f"Tỷ giá {currency} đang dùng mặc định ({rate:f}); Admin chưa cấu hình.")
        amount = native * rate
        fee_rate = (Decimal(str(account.service_fee_rate)) if account.service_fee_rate is not None else default_fee)
        spend += amount
        fee += amount * fee_rate
        counted += 1
        if account.last_report_synced_at:
            stamp = account.last_report_synced_at
            stamps.append(stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc))
    problems = []
    if unsynced:
        problems.append(f"{unsynced}/{len(accounts)} TKQC đang hoạt động chưa đồng bộ chi tiêu hôm nay.")
    if no_rate:
        problems.append(f"Thiếu tỷ giá {', '.join(sorted(no_rate))}.")
    if not counted and not problems:
        problems.append("Không có TKQC nào có dữ liệu chi tiêu hôm nay.")
    elif inactive:
        result["warnings"].append(f"{inactive} TKQC không hoạt động, không có dữ liệu hôm nay (không tính).")
    if counted:
        result["spend"], result["fee"] = spend, fee
    result["by_currency"] = by_currency
    result["error"] = " ".join(problems) or None
    result["warnings"] = sorted(set(result["warnings"]))
    result["synced_at"] = min(stamps).isoformat() if stamps else None
    return result


# ---------------------------------------------------------------- đối chiếu

def reconcile(customer: Customer, sheet: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """Ghép số Sheet và số Meta. Hàm thuần."""
    total = None
    if meta["spend"] is not None:
        total = (meta["spend"] + meta["fee"]).quantize(CENT, rounding=ROUND_HALF_UP)
    complete = meta["error"] is None and total is not None
    balance = sheet["balance"]
    remaining = None
    if balance is not None:
        unrecorded = max((total or ZERO) - sheet["recorded_today"], ZERO)
        remaining = (balance - unrecorded).quantize(CENT, rounding=ROUND_HALF_UP)
    if remaining is not None and remaining < 0:
        negative: Optional[bool] = True
    elif remaining is not None and complete:
        negative = False
    else:
        negative = None
    return {
        "customer_id": customer.id,
        "customer_name": customer.name,
        "connected": bool((customer.telegram_chat_id or "").strip()),
        "sheet_balance": _money(balance),
        "today_meta_spend": _money(meta["spend"]),
        "today_meta_fee": _money(meta["fee"]),
        "today_meta_total": _money(total),
        "spend_by_currency": {code: format(value, "f") for code, value in sorted(meta["by_currency"].items())},
        "sheet_recorded_today": _money(sheet["recorded_today"]) if balance is not None else None,
        "remaining_budget": _money(remaining),
        "is_negative": negative,
        "complete": complete and balance is not None,
        "sheet_error": sheet["error"],
        "meta_error": meta["error"],
        "warnings": [*sheet["warnings"], *meta["warnings"]],
        "meta_synced_at": meta["synced_at"],
    }


def reconcile_customers(db: Session, customers: list[Customer], now: Optional[datetime] = None) -> list[dict[str, Any]]:
    """Người gọi chịu trách nhiệm chỉ truyền khách trong phạm vi."""
    if not customers:
        return []
    now = now or datetime.now(timezone.utc)
    meta = _meta_figures(db, customers, now)
    sheets = _sheet_figures(db, customers, now)
    return [reconcile(c, sheets[c.id], meta[c.id]) for c in customers]
