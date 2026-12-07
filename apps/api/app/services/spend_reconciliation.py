"""Đối soát Chi tiêu Sheet gửi khách ↔ Meta CRM theo từng ID TKQC (act_id) & Tự động Backup vào Sheet Nội bộ.

Nguyên tắc:
- Tiền tính bằng Decimal, làm tròn ROUND_HALF_UP (AGENTS.md).
- Không triệt tiêu chéo: lệch dương ở TKQC A và lệch âm ở TKQC B vẫn báo MISMATCH.
- Giữ nguyên 100% các ô công thức ('=...') trên Sheet Nội bộ (đọc valueRenderOption='FORMULA' trước khi ghi).
- Ghi kèm Cell Note chi tiết từng act_id qua spreadsheets.batchUpdate.
- Tuyệt đối KHÔNG ghi đè lên Customer.public_sheet_url của nhân viên/khách.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from types import SimpleNamespace
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import (
    SERVICE_ACCOUNT_FILE_ENV,
    SERVICE_ACCOUNT_JSON_ENV,
    GoogleSheetsConnector,
    parse_spreadsheet_url,
    sheets_read_batch,
)
from app.core.config import settings
from app.core.google_service_account import load_service_account_info
from app.models.ad_account import AdAccount
from app.models.app_setting import AppSetting
from app.models.campaign import Campaign
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.models.spend import SpendSnapshot
from app.models.via import SyncedAdAccount
from app.services.app_settings import get_customer_fee_for_month, get_fx_rates, get_fx_rates_for_month
from app.services.customer_sheets import (
    _extract_gid_from_url,
    _resolve_active_source,
    extract_act_ids_from_cell,
    extract_c4_act_ids_from_tab,
    format_plain_account_id,
    prefetch_direct_sheet_tabs,
    read_customer_direct_sheet_tab,
)
from app.services.sheet_report_store import latest_snapshot
from app.services.via_manager import decrypt_via_credentials, encrypt_via_credentials

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

_RECON_CACHE_KEY = "spend_recon_summary_cache"
_RECON_CACHE_MONTH_PREFIX = "spend_recon_summary:"
_AUTO_BACKUP_KEY = "internal_sheet_auto_backup"
_BACKUP_CHECKSUM_KEY = "internal_backup_checksums"


def _round_money(val: Decimal) -> Decimal:
    return val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _fmt_vnd_compact(val: Decimal) -> str:
    rounded = int(_round_money(val))
    return f"{rounded:,}".replace(",", ".") + "đ"


def _to_decimal(raw: Any) -> Optional[Decimal]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    text = str(raw).strip().replace(",", "")
    if not text:
        return None
    try:
        d = Decimal(text)
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _load_json_setting(session: Session, key: str, default: Any) -> Any:
    row = session.get(AppSetting, key)
    if row is None or not row.encrypted_value:
        return default
    try:
        data = decrypt_via_credentials(row.encrypted_value)
        return data.get("payload", default) if isinstance(data, dict) else default
    except Exception:
        try:
            return json.loads(row.encrypted_value)
        except Exception:
            return default


def _save_json_setting(session: Session, key: str, payload: Any, actor: str = "system") -> None:
    enc = encrypt_via_credentials({"payload": payload})
    row = session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, encrypted_value=enc, updated_by=actor))
    else:
        row.encrypted_value = enc
        row.updated_by = actor
    session.flush()


def get_spend_recon_cache(session: Session, month: Optional[str] = None) -> dict[int, dict[str, Any]]:
    target_month = month or datetime.now(VN_TZ).strftime("%Y-%m")
    raw = _load_json_setting(session, f"{_RECON_CACHE_MONTH_PREFIX}{target_month}", None)
    if raw is None and month is None:
        raw = _load_json_setting(session, _RECON_CACHE_KEY, {})
    if not isinstance(raw, dict):
        return {}
    out: dict[int, dict[str, Any]] = {}
    for k, v in raw.items():
        try:
            if isinstance(v, dict):
                out[int(k)] = v
        except (ValueError, TypeError):
            continue
    return out


def get_internal_backup_settings(session: Session) -> dict[str, Any]:
    raw = _load_json_setting(session, _AUTO_BACKUP_KEY, {})
    if not isinstance(raw, dict):
        raw = {}
    return {
        "enabled": bool(raw.get("enabled", False)),
        "last_run_at": raw.get("last_run_at"),
        "last_summary": raw.get("last_summary"),
    }


def set_internal_backup_settings(session: Session, *, enabled: bool, actor: str = "admin") -> dict[str, Any]:
    cur = get_internal_backup_settings(session)
    cur["enabled"] = bool(enabled)
    _save_json_setting(session, _AUTO_BACKUP_KEY, cur, actor=actor)
    return cur


def _extract_sheet_spend_from_tab(
    tab: Optional[dict[str, Any]],
    period: str,
) -> tuple[Optional[Decimal], dict[str, Decimal], set[str]]:
    """Đọc tổng chi tiêu từ tab Sheet, chi tiêu từng act_id và tập ID TKQC trên Sheet."""
    if not tab:
        return None, {}, set()

    col_map = tab.get("column_mapping") or {}
    preferred_cols: list[str] = []
    for key in ("spend_vnd", "spend_original", "billing_total"):
        col_letter = col_map.get(key)
        if col_letter and col_letter not in preferred_cols:
            preferred_cols.append(str(col_letter).upper())
    for fallback_col in ("F", "E", "G", "D"):
        if fallback_col not in preferred_cols:
            preferred_cols.append(fallback_col)

    per_row_spend: dict[str, Decimal] = {}
    sheet_act_ids: set[str] = set(extract_c4_act_ids_from_tab(tab))

    for row in tab.get("account_rows") or []:
        row_acts = extract_act_ids_from_cell(row.get("account_id"))
        if not row_acts:
            continue
        for a in row_acts:
            sheet_act_ids.add(a)

        cell_by_col: dict[str, Any] = {}
        for cell in row.get("cells") or []:
            addr = str(cell.get("address") or "")
            m_col = re.match(r"^([A-Z]+)", addr)
            if m_col:
                cell_by_col[m_col.group(1).upper()] = cell.get("value")

        row_val: Optional[Decimal] = None
        if row.get("spend_vnd") is not None:
            row_val = _to_decimal(row.get("spend_vnd"))
        elif row.get("spend") is not None:
            row_val = _to_decimal(row.get("spend"))
        if row_val is None:
            for col_letter in preferred_cols:
                cand = _to_decimal(cell_by_col.get(col_letter))
                if cand is not None:
                    row_val = cand
                    break

        if row_val is not None:
            rounded_row = _round_money(row_val)
            # Nếu 1 dòng ghi nhiều act_id, gắn cho act_id đầu tiên hoặc cộng dồn từng dòng riêng
            if len(row_acts) == 1:
                per_row_spend[row_acts[0]] = per_row_spend.get(row_acts[0], Decimal("0")) + rounded_row

    totals = tab.get("tab_source_totals") or {}
    p_totals = (tab.get("period_totals") or {}).get(period) or {}
    for block in (totals, p_totals):
        for field in ("spend_vnd", "spend_original", "billing_total"):
            val = _to_decimal((block.get(field) or {}).get("value"))
            if val is not None:
                return _round_money(val), per_row_spend, sheet_act_ids

    if per_row_spend:
        return _round_money(sum(per_row_spend.values(), Decimal("0"))), per_row_spend, sheet_act_ids
    return None, per_row_spend, sheet_act_ids


def _convert_to_vnd(amount: Decimal, currency: str, fx_rates: dict[str, float]) -> tuple[Decimal, bool]:
    curr = (currency or "VND").strip().upper()
    if curr == "VND":
        return _round_money(amount), False
    raw_rate = fx_rates.get(curr)
    if raw_rate is None or float(raw_rate) <= 0:
        # Không nhân ngầm với 1 cho ngoại tệ lạ chưa cấu hình tỷ giá
        return Decimal("0"), True
    rate = Decimal(str(raw_rate))
    return _round_money(amount * rate), False


def _meta_spend_for_accounts(
    session: Session,
    synced_accounts: list[SyncedAdAccount],
    period: str,
    fx_rates: dict[str, float],
    customer_id: Optional[int] = None,
) -> tuple[Decimal, dict[str, Decimal], dict[str, Decimal], dict[str, Decimal], list[str]]:
    """Tổng hợp chi tiêu Meta CRM đúng trong tháng YYYY-MM quy đổi sang VND (không fallback amount_spent toàn đời)."""
    year, month = (int(p) for p in period.split("-", 1))
    now_vn = datetime.now(VN_TZ)
    current_month = now_vn.strftime("%Y-%m")
    today_vn = now_vn.date()
    today_start_utc = datetime(today_vn.year, today_vn.month, today_vn.day, 0, 0, 0, tzinfo=VN_TZ).astimezone(timezone.utc)
    period_start = datetime(year, month, 1, 0, 0, 0, tzinfo=VN_TZ).astimezone(timezone.utc)
    if month == 12:
        period_end = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=VN_TZ).astimezone(timezone.utc)
    else:
        period_end = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=VN_TZ).astimezone(timezone.utc)

    act_spend_native: dict[str, Decimal] = {}
    act_spend_vnd: dict[str, Decimal] = {}
    by_currency: dict[str, Decimal] = {}
    missing_fx_currencies: set[str] = set()
    total_vnd = Decimal("0")

    act_candidates = list({
        item
        for a in synced_accounts
        for clean in (format_plain_account_id(a.act_id),)
        for item in (clean, f"act_{clean}")
    })
    ad_acc_by_meta: dict[str, AdAccount] = {}
    if act_candidates:
        for ad_acc in session.scalars(
            select(AdAccount).where(AdAccount.meta_ad_account_id.in_(act_candidates))
        ).all():
            ad_acc_by_meta[format_plain_account_id(ad_acc.meta_ad_account_id)] = ad_acc

    for acc in synced_accounts:
        clean_act = format_plain_account_id(acc.act_id)
        curr = (acc.currency or "VND").upper()
        val_dec = Decimal("0")
        has_today_snapshot = False

        from app.services.customer_campaign_spend import uses_campaign_spend, customer_campaign_spend
        if uses_campaign_spend(session, acc):
            from calendar import monthrange
            from datetime import date as _date
            end = min(_date(year, month, monthrange(year, month)[1]), today_vn)
            split = customer_campaign_spend(session, acc, customer_id or acc.customer_id, _date(year, month, 1), end)
            for code, amount in split.by_currency.items():
                by_currency[code] = by_currency.get(code, Decimal("0")) + amount
                converted, missing = _convert_to_vnd(amount, code, fx_rates)
                if missing:
                    missing_fx_currencies.add(code)
                total_vnd += converted
                act_spend_vnd[clean_act] = act_spend_vnd.get(clean_act, Decimal("0")) + converted
            act_spend_native[clean_act] = split.by_currency.get(curr, Decimal("0"))
            continue

        ad_acc = ad_acc_by_meta.get(clean_act)
        if ad_acc is not None:
            from datetime import date as _date
            period_start_date = _date(year, month, 1)
            if month == 12:
                period_end_date = _date(year + 1, 1, 1)
            else:
                period_end_date = _date(year, month + 1, 1)
            camps = session.scalars(
                select(Campaign).where(Campaign.ad_account_id == ad_acc.id)
            ).all()
            scoped_camps = [
                c for c in camps
                if str(c.meta_campaign_id or "").startswith(("daily_sync_", "monthly_sync_"))
                or (
                    c.report_period_start is not None
                    and c.report_period_end is not None
                    and c.report_period_start >= period_start_date
                    and c.report_period_end < period_end_date
                )
            ]
            monthly_camps = [c for c in scoped_camps if str(c.meta_campaign_id or "").startswith("monthly_sync_")]
            daily_camps = [c for c in scoped_camps if str(c.meta_campaign_id or "").startswith("daily_sync_")]
            monthly_camp_ids = {c.id for c in monthly_camps}
            daily_camp_ids = {c.id for c in daily_camps}
            if monthly_camps or daily_camps:
                camp_ids = [c.id for c in (monthly_camps + daily_camps)]
            else:
                camp_ids = [c.id for c in scoped_camps]
            if camp_ids:
                snaps = session.scalars(
                    select(SpendSnapshot)
                    .where(
                        SpendSnapshot.campaign_id.in_(camp_ids),
                        SpendSnapshot.data_status == "VERIFIED",
                        SpendSnapshot.snapshot_at >= period_start,
                        SpendSnapshot.snapshot_at < period_end,
                    )
                    .order_by(SpendSnapshot.campaign_id, SpendSnapshot.snapshot_at.desc())
                ).all()
                latest_by_camp: dict[int, SpendSnapshot] = {}
                for s in snaps:
                    latest_by_camp.setdefault(s.campaign_id, s)
                    snap_at = s.snapshot_at
                    if snap_at.tzinfo is None:
                        snap_at = snap_at.replace(tzinfo=timezone.utc)
                    if snap_at >= today_start_utc:
                        has_today_snapshot = True
                if latest_by_camp:
                    if monthly_camp_ids or daily_camp_ids:
                        monthly_sum = sum(
                            (Decimal(str(s.spend_amount)) for cid, s in latest_by_camp.items() if cid in monthly_camp_ids),
                            Decimal("0"),
                        )
                        daily_sum = sum(
                            (Decimal(str(s.spend_amount)) for cid, s in latest_by_camp.items() if cid in daily_camp_ids),
                            Decimal("0"),
                        )
                        val_dec = max(monthly_sum, daily_sum)
                    else:
                        val_dec = sum((Decimal(str(s.spend_amount)) for s in latest_by_camp.values()), Decimal("0"))

        # Chỉ cộng thêm spend_today nếu đang xem tháng hiện tại và hôm nay chưa có SpendSnapshot
        if period == current_month and not has_today_snapshot:
            today_dec = _to_decimal(getattr(acc, "spend_today", None))
            if today_dec is not None and today_dec > 0:
                val_dec += today_dec

        native_dec = val_dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if curr != "VND" else _round_money(val_dec)
        vnd_dec, is_missing_fx = _convert_to_vnd(val_dec, curr, fx_rates)
        if is_missing_fx:
            missing_fx_currencies.add(curr)
        act_spend_native[clean_act] = native_dec
        act_spend_vnd[clean_act] = vnd_dec
        by_currency[curr] = by_currency.get(curr, Decimal("0")) + native_dec
        total_vnd += vnd_dec

    return _round_money(total_vnd), act_spend_vnd, act_spend_native, by_currency, sorted(missing_fx_currencies)


def reconcile_customers_for_month(session: Session, customers: list[Customer], period: str) -> list[dict[str, Any]]:
    with sheets_read_batch():
        # Gom theo workbook và nạp trước các tab cần đọc: ~1 request metadata + 1 request gộp nhiều tab
        # cho mỗi file Sheet, thay vì 1 request/khách (quota Google Sheets ~60 lượt đọc/phút).
        # Gộp cả Sheet khách lẫn Sheet Nội bộ trong MỘT lượt: tab cùng workbook đi chung một request.
        internal_targets = [_internal_sheet_target(c) for c in customers if (c.internal_sheet_url or "").strip()]
        prefetch_direct_sheet_tabs([*customers, *internal_targets], period=period)
        return [reconcile_customer_sheet_vs_meta(session, c.id, period=period, save_cache=True) for c in customers]


def _internal_sheet_target(customer):
    """Đích đọc Sheet Nội bộ; dùng chung cho nạp trước và đọc để hai bên luôn chọn cùng một tab."""
    return SimpleNamespace(name=customer.name, public_sheet_url=customer.internal_sheet_url,
                           sheet_url=None, sheet_tab_name=customer.internal_sheet_tab_name)


def _read_reconciliation_tab(customer, period):
    result = read_customer_direct_sheet_tab(customer, period=period)
    tab = result.get("tab")
    if not isinstance(tab, dict):
        raise ValueError(f"Chưa đọc được tab Sheet tháng {period}.")
    from app.services.teams import _extract_month_match
    match = _extract_month_match(str(result.get("tab_title") or ""), customer.name)
    if match and match[1] != int(period[5:]):
        raise ValueError(f"Không có tab Sheet đúng tháng {period}; không dùng số tháng khác.")
    if tab and (tab.get("profile_status") in {"SOURCE_ERROR", "STRUCTURE_ERROR"}
                or (tab.get("source_periods") and period not in tab["source_periods"])
                or tab.get("source_config_period") not in (None, period)):
        raise ValueError(f"Dữ liệu Sheet chưa xác minh đúng tháng {period}.")
    return tab


def reconcile_customer_sheet_vs_meta(
    session: Session,
    customer_id: int,
    *,
    period: Optional[str] = None,
    tab_override: Optional[dict[str, Any]] = None,
    save_cache: bool = True,
) -> dict[str, Any]:
    """Đối soát chi tiêu Sheet gửi khách ↔ Meta CRM chi tiết theo từng ID TKQC (không triệt tiêu chéo)."""
    cust = session.get(Customer, customer_id)
    if cust is None:
        raise ValueError("Không tìm thấy khách hàng")

    target_period = period or datetime.now(VN_TZ).strftime("%Y-%m")
    tab: Optional[dict[str, Any]] = tab_override
    sheet_source = "none"
    sheet_error: Optional[str] = None

    if tab is None and ((cust.public_sheet_url or "").strip() or (cust.sheet_url or "").strip()):
        try:
            tab = _read_reconciliation_tab(cust, target_period)
            sheet_source = "public_sheet_url" if (cust.public_sheet_url or "").strip() else "sheet_url"
        except Exception as exc:
            sheet_error = str(exc)

    internal_tab = None
    internal_error = None
    internal_source = "none"
    if (cust.internal_sheet_url or "").strip():
        try:
            internal_tab = _read_reconciliation_tab(_internal_sheet_target(cust), target_period)
            internal_source = "internal_sheet_url"
        except Exception as exc:
            internal_error = str(exc)
    else:
        src = session.scalar(
            select(SheetReportSource)
            .where(SheetReportSource.period == target_period, SheetReportSource.active.is_(True))
            .order_by(SheetReportSource.id.desc())
            .limit(1)
        )
        if src is not None:
            snap = latest_snapshot(session, src.id)
            link = session.scalar(
                select(SheetReportCustomerLink).where(
                    SheetReportCustomerLink.source_id == src.id,
                    SheetReportCustomerLink.customer_id == cust.id,
                    SheetReportCustomerLink.active.is_(True),
                )
            )
            if link:
                internal_source = "sheet_report_source"
                internal_error = "Chưa có dữ liệu bảng nội bộ đúng tháng đang chọn."
            if snap and link and isinstance(snap.report, dict):
                for item in snap.report.get("customers") or []:
                    if item.get("sheet_id") == link.sheet_id:
                        internal_tab = item
                        internal_source = "sheet_report_source"
                        internal_error = None
                        break

    sheet_spend, per_row_sheet, sheet_act_ids = _extract_sheet_spend_from_tab(tab, target_period)
    internal_spend, _, _ = _extract_sheet_spend_from_tab(internal_tab, target_period)
    if internal_tab is not None and internal_spend is None and internal_error is None:
        internal_error = "Không có chi tiêu bảng nội bộ đúng tháng đang chọn."

    from app.services.customer_campaign_spend import accounts_for_customer, uses_campaign_spend, customer_campaign_spend
    assigned_accs = accounts_for_customer(session, cust.id)
    assigned_by_act = {a.act_id.replace("act_", "").strip(): a for a in assigned_accs}

    extra_c4 = [cid for cid in sheet_act_ids if cid not in assigned_by_act]
    extra_accs = (
        session.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_(extra_c4))).all()
        if extra_c4
        else []
    )
    extra_by_act = {a.act_id.replace("act_", "").strip(): a for a in extra_accs}

    fx_rates = get_fx_rates_for_month(session, target_period)
    fee_rate = get_customer_fee_for_month(session, cust.id, target_period, cust.fee_rate)
    meta_total_vnd, act_spend_vnd_map, act_spend_native_map, by_currency, missing_fx_currencies = _meta_spend_for_accounts(
        session, assigned_accs, target_period, fx_rates, customer_id=cust.id
    )
    from calendar import monthrange
    from datetime import date as _date
    year, month = map(int, target_period.split("-"))
    split_end = min(_date(year, month, monthrange(year, month)[1]), datetime.now(VN_TZ).date())
    meta_errors = []
    for account in assigned_accs:
        if uses_campaign_spend(session, account):
            split = customer_campaign_spend(session, account, cust.id, _date(year, month, 1), split_end)
            if not split.complete:
                meta_errors.append(f"TKQC {account.act_id}: {split.error or 'chưa đủ dữ liệu Campaign theo ngày.'}")
            if split.unassigned:
                meta_errors.append(f"TKQC {account.act_id}: còn Campaign chưa xác định khách hàng.")

    all_act_ids = list(dict.fromkeys(list(assigned_by_act.keys()) + sorted(sheet_act_ids)))
    account_details: list[dict[str, Any]] = []
    has_per_row_sheet = bool(per_row_sheet)

    for clean_act in all_act_ids:
        acc = assigned_by_act.get(clean_act) or extra_by_act.get(clean_act)
        in_crm = clean_act in assigned_by_act
        in_sheet = clean_act in sheet_act_ids

        meta_val_vnd = act_spend_vnd_map.get(clean_act, Decimal("0")) if in_crm else Decimal("0")
        meta_val_native = act_spend_native_map.get(clean_act, Decimal("0")) if in_crm else Decimal("0")
        sheet_val_vnd = per_row_sheet.get(clean_act, Decimal("0")) if in_sheet else Decimal("0")
        diff = _round_money(meta_val_vnd - sheet_val_vnd)

        if not in_crm and in_sheet:
            reason = "MISSING_IN_CRM"
        elif in_crm and not in_sheet:
            if meta_val_vnd == Decimal("0") and sheet_val_vnd == Decimal("0"):
                reason = "INACTIVE_IN_MONTH"
            else:
                reason = "MISSING_ON_SHEET"
        elif has_per_row_sheet:
            if abs(diff) <= Decimal("1000"):
                reason = "MATCHED"
            elif diff > 0:
                reason = "SHEET_UNDER"
            else:
                reason = "SHEET_OVER"
        else:
            reason = "MATCHED"

        account_details.append({
            "act_id": clean_act,
            "name": acc.name if acc else f"TKQC {clean_act} (chưa sync CRM)",
            "currency": (acc.currency or "VND") if acc else "VND",
            "status_dot": acc.status_dot if acc else "UNKNOWN",
            "assigned": in_crm,
            "in_c4": in_sheet,
            "meta_spend": str(meta_val_vnd),
            "meta_spend_vnd": str(meta_val_vnd),
            "meta_spend_native": str(meta_val_native),
            "sheet_row_spend": str(sheet_val_vnd) if (in_sheet and has_per_row_sheet) else ("0" if not in_sheet else None),
            "sheet_spend_vnd": str(sheet_val_vnd) if (in_sheet and has_per_row_sheet) else ("0" if not in_sheet else None),
            "diff": str(diff),
            "abs_diff": str(abs(diff)),
            "reason": reason,
        })

    # Đẩy các TKQC bị lệch lên đầu bảng, tài khoản không dùng tháng này xuống cuối
    account_details.sort(
        key=lambda a: (
            0 if a["reason"] not in ("MATCHED", "INACTIVE_IN_MONTH") else (1 if a["reason"] == "MATCHED" else 2),
            -float(a["abs_diff"]),
        )
    )

    crm_account_count = sum(
        1 for a in account_details if a["assigned"] and a["reason"] != "INACTIVE_IN_MONTH"
    )
    sheet_account_count = len(sheet_act_ids)
    mismatched_accounts = [a for a in account_details if a["reason"] not in ("MATCHED", "INACTIVE_IN_MONTH")]
    mismatched_accounts_count = len(mismatched_accounts)

    if has_per_row_sheet or mismatched_accounts:
        abs_total_discrepancy = sum((Decimal(a["abs_diff"]) for a in mismatched_accounts), Decimal("0"))
    elif sheet_spend is not None:
        abs_total_discrepancy = abs(_round_money(meta_total_vnd - sheet_spend))
    else:
        abs_total_discrepancy = Decimal("0")

    has_meta = crm_account_count > 0
    if sheet_spend is None and not has_meta and sheet_account_count == 0:
        discrepancy_status = "NO_DATA"
        net_discrepancy: Optional[Decimal] = None
    elif sheet_spend is None and not has_per_row_sheet and sheet_account_count == 0:
        discrepancy_status = "NO_DATA"
        net_discrepancy = meta_total_vnd
    else:
        net_discrepancy = _round_money(meta_total_vnd - (sheet_spend or Decimal("0")))
        abs_net = abs(net_discrepancy)
        total_pct_ok = sheet_spend is not None and sheet_spend > 0 and (abs_net / sheet_spend) <= Decimal("0.001")
        total_mismatch = sheet_spend is not None and abs_net > Decimal("1000") and not total_pct_ok
        count_mismatch = crm_account_count != sheet_account_count and (has_meta or sheet_account_count > 0)
        if mismatched_accounts_count > 0 or count_mismatch or total_mismatch:
            discrepancy_status = "MISMATCH"
        else:
            discrepancy_status = "MATCHED"

    if meta_errors:
        discrepancy_status = "NO_DATA"
        net_discrepancy = None
    primary_currency = "VND"

    if discrepancy_status == "NO_DATA":
        discrepancy_summary = "Chưa có dữ liệu"
    elif discrepancy_status == "MATCHED":
        discrepancy_summary = f"{sheet_account_count}/{crm_account_count} TKQC · Khớp"
    else:
        parts: list[str] = []
        for a in mismatched_accounts[:3]:
            d_val = Decimal(a["diff"])
            plain_id = format_plain_account_id(a["act_id"])
            short_id = plain_id[-6:] if len(plain_id) > 6 else plain_id
            if a["reason"] == "MISSING_ON_SHEET":
                parts.append(f"{short_id}: thiếu trên Sheet ({_fmt_vnd_compact(d_val)})")
            elif a["reason"] == "MISSING_IN_CRM":
                parts.append(f"{short_id}: thiếu trên CRM")
            elif d_val > 0:
                parts.append(f"{short_id}: thiếu {_fmt_vnd_compact(d_val)}")
            else:
                parts.append(f"{short_id}: thừa {_fmt_vnd_compact(abs(d_val))}")
        detail_txt = " · ".join(parts)
        discrepancy_summary = f"{sheet_account_count}/{crm_account_count} TKQC · {mismatched_accounts_count} TK lệch" + (
            f" ({detail_txt})" if detail_txt else ""
        )

    result = {
        "customer_id": cust.id,
        "customer_name": cust.name,
        "period": target_period,
        "discrepancy_month": target_period,
        "sheet_source": sheet_source,
        "sheet_error": sheet_error,
        "source_version": 2,
        "internal_sheet_spend_vnd": str(internal_spend) if internal_spend is not None else None,
        "internal_sheet_error": internal_error,
        "internal_sheet_source": internal_source,
        "internal_sheet_status": "ERROR" if internal_error else ("OK" if internal_spend is not None else "MISSING"),
        "meta_error": " ".join(meta_errors) or None,
        "sheet_spend": str(sheet_spend) if sheet_spend is not None else None,
        "sheet_spend_vnd": str(sheet_spend) if sheet_spend is not None else None,
        "meta_spend": str(meta_total_vnd) if not meta_errors else None,
        "meta_spend_vnd": str(meta_total_vnd) if not meta_errors else None,
        "fee_rate": str(fee_rate),
        "fee_amount_vnd": str(_round_money(meta_total_vnd * fee_rate)) if not meta_errors else None,
        "fx_rates": fx_rates,
        "missing_fx_currencies": missing_fx_currencies,
        "spend_discrepancy": str(net_discrepancy) if net_discrepancy is not None else None,
        "net_discrepancy_vnd": str(net_discrepancy) if net_discrepancy is not None else None,
        "abs_discrepancy": str(_round_money(abs_total_discrepancy)),
        "abs_discrepancy_vnd": str(_round_money(abs_total_discrepancy)),
        "discrepancy_status": discrepancy_status,
        "crm_account_count": crm_account_count,
        "sheet_account_count": sheet_account_count,
        "mismatched_accounts_count": mismatched_accounts_count,
        "discrepancy_summary": discrepancy_summary,
        "currency": primary_currency,
        "per_currency": {k: str(v) for k, v in by_currency.items()},
        "accounts": account_details,
        "checked_at": datetime.now(VN_TZ).isoformat(),
    }

    if save_cache:
        month_key = f"{_RECON_CACHE_MONTH_PREFIX}{target_period}"
        cache = _load_json_setting(session, month_key, {})
        if not isinstance(cache, dict):
            cache = {}
        cache[str(cust.id)] = {
            **{key: result[key] for key in ("source_version", "internal_sheet_spend_vnd", "internal_sheet_error", "internal_sheet_source", "internal_sheet_status", "meta_error")},
            "sheet_spend": result["sheet_spend"],
            "sheet_spend_vnd": result["sheet_spend_vnd"],
            "meta_spend": result["meta_spend"],
            "meta_spend_vnd": result["meta_spend_vnd"],
            "spend_discrepancy": result["spend_discrepancy"],
            "net_discrepancy_vnd": result["net_discrepancy_vnd"],
            "abs_discrepancy": result["abs_discrepancy"],
            "abs_discrepancy_vnd": result["abs_discrepancy_vnd"],
            "discrepancy_status": discrepancy_status,
            "discrepancy_month": target_period,
            "sheet_error": sheet_error,
            "crm_account_count": crm_account_count,
            "sheet_account_count": sheet_account_count,
            "mismatched_accounts_count": mismatched_accounts_count,
            "discrepancy_summary": discrepancy_summary,
            "currency": primary_currency,
            "period": target_period,
            "updated_at": result["checked_at"],
        }
        _save_json_setting(session, month_key, cache, actor="reconcile")

    return result


def _get_google_write_token() -> Optional[str]:
    service_account_file = os.environ.get(SERVICE_ACCOUNT_FILE_ENV, "")
    service_account_json = os.environ.get(SERVICE_ACCOUNT_JSON_ENV, "")
    if not (service_account_file or service_account_json):
        return None
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        file_path = service_account_file if service_account_file and os.path.exists(service_account_file) else ""
        info = load_service_account_info(file_path, service_account_json)
        if info is None:
            return None
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
        )
        creds.refresh(Request())
        return creds.token
    except Exception as exc:
        logger.warning("Không lấy được Google Sheets write token: %s", exc)
        return None


def _build_backup_note(recon: dict[str, Any]) -> str:
    now_vn = datetime.now(VN_TZ).strftime("%d/%m/%Y %H:%M")
    lines = [
        f"[ADSOS Backup {now_vn} VN]",
        f"Khách: {recon['customer_name']} ({recon['period']})",
        f"TKQC: CRM {recon['crm_account_count']} / Sheet {recon['sheet_account_count']}",
        f"Meta CRM: {recon['meta_spend']} {recon['currency']}",
        f"Sheet Khách: {recon['sheet_spend'] or 'N/A'} {recon['currency']}",
        f"Đối soát: {recon['discrepancy_summary']}",
        "Chi tiết TKQC:",
    ]
    for acc in recon.get("accounts") or []:
        lines.append(
            f"- {format_plain_account_id(acc['act_id'])}: Meta {acc['meta_spend']} / Sheet {acc['sheet_row_spend'] or '0'} "
            f"(Lệch {acc['diff']} · {acc['reason']})"
        )
    return "\n".join(lines)


def _resolve_internal_target(session: Session, cust: Customer, period: str) -> tuple[Optional[str], Optional[int], Optional[str]]:
    """Trả về (spreadsheet_id, gid, tab_title) của Sheet Nội bộ; tuyệt đối không dùng public_sheet_url."""
    raw_internal = (cust.internal_sheet_url or "").strip()
    if raw_internal:
        try:
            sid = parse_spreadsheet_url(raw_internal)
            gid = _extract_gid_from_url(raw_internal)
            return sid, gid, (cust.internal_sheet_tab_name or cust.name)
        except Exception:
            pass

    src = session.scalar(
        select(SheetReportSource)
        .where(SheetReportSource.period == period, SheetReportSource.active.is_(True))
        .order_by(SheetReportSource.id.desc())
        .limit(1)
    ) or _resolve_active_source(session, None)
    if src and (src.spreadsheet_id or "").strip():
        link = session.scalar(
            select(SheetReportCustomerLink).where(
                SheetReportCustomerLink.source_id == src.id,
                SheetReportCustomerLink.customer_id == cust.id,
                SheetReportCustomerLink.active.is_(True),
            )
        )
        if link:
            return src.spreadsheet_id, link.sheet_id, link.source_title
    return None, None, None


def backup_customer_spend_to_internal_sheet(
    session: Session,
    *,
    customer_ids: Optional[list[int]] = None,
    period: Optional[str] = None,
    dry_run: bool = True,
    connector_factory: Optional[Any] = None,
    actor: str = "admin",
) -> dict[str, Any]:
    """Đối soát & Backup chi tiêu Meta vào Sheet Nội bộ (giữ 100% ô công thức '=', kèm Cell Note)."""
    target_period = period or datetime.now(VN_TZ).strftime("%Y-%m")
    stmt = select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.name, Customer.id)
    if customer_ids:
        stmt = stmt.where(Customer.id.in_(customer_ids))
    customers = session.scalars(stmt).all()

    checksums = _load_json_setting(session, _BACKUP_CHECKSUM_KEY, {})
    if not isinstance(checksums, dict):
        checksums = {}

    write_token = None if dry_run else _get_google_write_token()
    results: list[dict[str, Any]] = []
    written_count = 0
    skipped_unchanged = 0
    skipped_no_internal = 0
    mismatch_count = 0

    for cust in customers:
        recon = reconcile_customer_sheet_vs_meta(session, cust.id, period=target_period, save_cache=True)
        if recon["discrepancy_status"] == "MISMATCH":
            mismatch_count += 1

        sid, gid, tab_title = _resolve_internal_target(session, cust, target_period)
        if not sid or not tab_title:
            skipped_no_internal += 1
            results.append({
                "customer_id": cust.id,
                "customer_name": cust.name,
                "status": "SKIPPED_NO_INTERNAL_SHEET",
                "reason": "Chưa có Link Sheet Nội bộ (không ghi đè public_sheet_url).",
                "reconciliation": recon,
            })
            continue

        if (cust.public_sheet_url or "").strip():
            try:
                pub_sid = parse_spreadsheet_url(cust.public_sheet_url)
                pub_gid = _extract_gid_from_url(cust.public_sheet_url)
                if pub_sid == sid and (pub_gid is None or gid is None or pub_gid == gid):
                    skipped_no_internal += 1
                    results.append({
                        "customer_id": cust.id,
                        "customer_name": cust.name,
                        "status": "BLOCKED_PUBLIC_SHEET",
                        "reason": "Từ chối ghi vì trùng public_sheet_url.",
                        "reconciliation": recon,
                    })
                    continue
            except Exception:
                pass

        checksum_payload = json.dumps(
            {
                "period": recon["period"],
                "meta_spend": recon["meta_spend"],
                "sheet_spend": recon["sheet_spend"],
                "status": recon["discrepancy_status"],
                "accounts": [(a["act_id"], a["meta_spend"], a["sheet_row_spend"]) for a in recon["accounts"]],
            },
            sort_keys=True,
        )
        checksum = hashlib.sha256(checksum_payload.encode("utf-8")).hexdigest()
        checksum_key = f"{cust.id}:{target_period}"
        is_unchanged = checksums.get(checksum_key) == checksum

        escaped_title = tab_title.replace("'", "''")
        target_range = f"'{escaped_title}'!K2:L2"
        note_text = _build_backup_note(recon)

        formula_values: list[list[Any]] = []
        try:
            conn = (
                connector_factory(sid)
                if connector_factory is not None
                else GoogleSheetsConnector(spreadsheet_id=sid, use_mock=False)
            )
            formula_map = conn.batch_get_values([target_range], value_render_option="FORMULA")
            formula_values = formula_map.get(target_range) or []
        except Exception as exc:
            logger.debug("Formula pre-check fallback for %s: %s", target_range, exc)

        row_cells = formula_values[0] if formula_values else []
        col_k_formula = str(row_cells[0]) if len(row_cells) > 0 and row_cells[0] is not None else ""
        col_l_formula = str(row_cells[1]) if len(row_cells) > 1 and row_cells[1] is not None else ""

        preserved_formula_cells: list[str] = []
        cells_to_write: list[dict[str, Any]] = []

        if col_k_formula.startswith("="):
            preserved_formula_cells.append(f"'{escaped_title}'!K2")
        else:
            cells_to_write.append({"range": f"'{escaped_title}'!K2", "value": recon["meta_spend"]})

        if col_l_formula.startswith("="):
            preserved_formula_cells.append(f"'{escaped_title}'!L2")
        else:
            cells_to_write.append({"range": f"'{escaped_title}'!L2", "value": recon["discrepancy_status"]})

        if dry_run:
            results.append({
                "customer_id": cust.id,
                "customer_name": cust.name,
                "status": "DRY_RUN_PREVIEW",
                "target_spreadsheet_id": sid,
                "target_gid": gid,
                "target_tab": tab_title,
                "unchanged": is_unchanged,
                "preserved_formula_cells": preserved_formula_cells,
                "cells_to_write": cells_to_write,
                "cell_note": note_text,
                "reconciliation": recon,
            })
            continue

        if is_unchanged:
            skipped_unchanged += 1
            results.append({
                "customer_id": cust.id,
                "customer_name": cust.name,
                "status": "SKIPPED_UNCHANGED",
                "target_spreadsheet_id": sid,
                "target_gid": gid,
                "target_tab": tab_title,
                "preserved_formula_cells": preserved_formula_cells,
                "reconciliation": recon,
            })
            continue

        execution_mode = "LOCAL_CHECKSUM_SAVED"
        if connector_factory is not None and hasattr(conn, "write_backup_cells"):
            conn.write_backup_cells(
                sheet_id=gid,
                tab_title=tab_title,
                cells_to_write=cells_to_write,
                note_cell={"row": 1, "col": 10, "note": note_text},
            )
            execution_mode = "CONNECTOR_WRITTEN"
        elif write_token and settings.app_env == "production" and settings.customer_sheets_writes_enabled:
            headers = {"Authorization": f"Bearer {write_token}", "Content-Type": "application/json"}
            with httpx.Client(timeout=20.0) as http_client:
                if cells_to_write:
                    http_client.post(
                        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}/values:batchUpdate",
                        headers=headers,
                        json={
                            "valueInputOption": "USER_ENTERED",
                            "data": [{"range": c["range"], "values": [[c["value"]]]} for c in cells_to_write],
                        },
                    )
                if gid is not None:
                    http_client.post(
                        f"https://sheets.googleapis.com/v4/spreadsheets/{sid}:batchUpdate",
                        headers=headers,
                        json={
                            "requests": [
                                {
                                    "updateCells": {
                                        "range": {
                                            "sheetId": int(gid),
                                            "startRowIndex": 1,
                                            "endRowIndex": 2,
                                            "startColumnIndex": 10,
                                            "endColumnIndex": 11,
                                        },
                                        "rows": [{"values": [{"note": note_text}]}],
                                        "fields": "note",
                                    }
                                }
                            ]
                        },
                    )
            execution_mode = "GOOGLE_SHEETS_WRITTEN"

        checksums[checksum_key] = checksum
        written_count += 1
        session.add(
            AuditLog(
                actor=actor,
                action="internal_sheet_spend_backup",
                entity_type="customer",
                entity_id=str(cust.id),
                detail={
                    "period": recon["period"],
                    "meta_spend": recon["meta_spend"],
                    "sheet_spend": recon["sheet_spend"],
                    "discrepancy_status": recon["discrepancy_status"],
                    "preserved_formula_cells": preserved_formula_cells,
                    "execution_mode": execution_mode,
                },
            )
        )
        results.append({
            "customer_id": cust.id,
            "customer_name": cust.name,
            "status": execution_mode,
            "target_spreadsheet_id": sid,
            "target_gid": gid,
            "target_tab": tab_title,
            "preserved_formula_cells": preserved_formula_cells,
            "cells_to_write": cells_to_write,
            "cell_note": note_text,
            "reconciliation": recon,
        })

    if not dry_run:
        _save_json_setting(session, _BACKUP_CHECKSUM_KEY, checksums, actor=actor)
        backup_cfg = get_internal_backup_settings(session)
        backup_cfg["last_run_at"] = datetime.now(VN_TZ).isoformat()
        backup_cfg["last_summary"] = {
            "total": len(results),
            "written": written_count,
            "skipped_unchanged": skipped_unchanged,
            "mismatch_count": mismatch_count,
        }
        _save_json_setting(session, _AUTO_BACKUP_KEY, backup_cfg, actor=actor)

    session.flush()
    return {
        "dry_run": dry_run,
        "period": target_period,
        "total_customers": len(results),
        "written_count": written_count,
        "skipped_unchanged": skipped_unchanged,
        "skipped_no_internal": skipped_no_internal,
        "mismatch_count": mismatch_count,
        "results": results,
    }
