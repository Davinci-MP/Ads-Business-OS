"""Đối soát Chi tiêu Sheet gửi khách ↔ Meta CRM & Tự động Backup vào Sheet Nội bộ.

Nguyên tắc:
- Tiền tính bằng Decimal, làm tròn ROUND_HALF_UP (AGENTS.md).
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
)
from app.core.config import settings
from app.core.google_service_account import load_service_account_info
from app.models.ad_account import AdAccount
from app.models.app_setting import AppSetting
from app.models.campaign import Campaign
from app.models.spend import SpendSnapshot
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.models.via import SyncedAdAccount
from app.services.customer_sheets import (
    _extract_gid_from_url,
    _resolve_active_source,
    extract_c4_act_ids_from_tab,
    normalize_act_id,
    read_customer_direct_sheet_tab,
)
from app.services.sheet_report_store import latest_snapshot
from app.services.via_manager import decrypt_via_credentials, encrypt_via_credentials

logger = logging.getLogger(__name__)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

_RECON_CACHE_KEY = "spend_recon_summary_cache"
_AUTO_BACKUP_KEY = "internal_sheet_auto_backup"
_BACKUP_CHECKSUM_KEY = "internal_backup_checksums"


def _round_money(val: Decimal) -> Decimal:
    return val.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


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


def get_spend_recon_cache(session: Session) -> dict[int, dict[str, Any]]:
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


def _extract_sheet_spend_from_tab(tab: Optional[dict[str, Any]], period: str) -> tuple[Optional[Decimal], dict[str, Decimal]]:
    """Đọc tổng chi tiêu từ tab Sheet và chi tiêu từng dòng act_id (nếu có)."""
    if not tab:
        return None, {}
    per_row_spend: dict[str, Decimal] = {}
    for row in tab.get("account_rows") or []:
        act_norm = normalize_act_id(row.get("account_id"))
        if not act_norm:
            continue
        row_val: Optional[Decimal] = None
        for cell in row.get("cells") or []:
            addr = str(cell.get("address") or "")
            col = re.match(r"^([A-Z]+)", addr)
            if col and col.group(1) in {"E", "F", "G"}:
                cand = _to_decimal(cell.get("value"))
                if cand is not None and cand > 0:
                    row_val = cand
                    break
        if row_val is not None:
            per_row_spend[act_norm] = per_row_spend.get(act_norm, Decimal("0")) + row_val

    totals = tab.get("tab_source_totals") or {}
    p_totals = (tab.get("period_totals") or {}).get(period) or {}
    for block in (totals, p_totals):
        for field in ("spend_vnd", "spend_original", "billing_total"):
            val = _to_decimal((block.get(field) or {}).get("value"))
            if val is not None:
                return _round_money(val), per_row_spend
    return None, per_row_spend


def _meta_spend_for_accounts(
    session: Session,
    synced_accounts: list[SyncedAdAccount],
    period: str,
) -> tuple[Decimal, dict[str, Decimal], dict[str, Decimal]]:
    """Tổng hợp chi tiêu Meta CRM theo từng act_id và theo tiền tệ."""
    year, month = (int(p) for p in period.split("-", 1))
    period_start = datetime(year, month, 1, 0, 0, 0, tzinfo=VN_TZ).astimezone(timezone.utc)
    if month == 12:
        period_end = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=VN_TZ).astimezone(timezone.utc)
    else:
        period_end = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=VN_TZ).astimezone(timezone.utc)

    act_spend: dict[str, Decimal] = {}
    by_currency: dict[str, Decimal] = {}
    total_dec = Decimal("0")

    act_candidates = list({
        item
        for a in synced_accounts
        for clean in (a.act_id.replace("act_", "").strip(),)
        for item in (clean, f"act_{clean}")
    })
    ad_acc_by_meta: dict[str, AdAccount] = {}
    if act_candidates:
        for ad_acc in session.scalars(
            select(AdAccount).where(AdAccount.meta_ad_account_id.in_(act_candidates))
        ).all():
            ad_acc_by_meta[ad_acc.meta_ad_account_id.replace("act_", "").strip()] = ad_acc

    for acc in synced_accounts:
        clean_act = acc.act_id.replace("act_", "").strip()
        curr = (acc.currency or "VND").upper()
        val_dec: Optional[Decimal] = None

        ad_acc = ad_acc_by_meta.get(clean_act)
        if ad_acc is not None:
            camp_ids = session.scalars(
                select(Campaign.id).where(Campaign.ad_account_id == ad_acc.id)
            ).all()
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
                if latest_by_camp:
                    val_dec = sum((Decimal(str(s.spend_amount)) for s in latest_by_camp.values()), Decimal("0"))

        if val_dec is None:
            raw_amt = acc.amount_spent if acc.amount_spent is not None else acc.total_spend
            parsed = _to_decimal(raw_amt)
            val_dec = parsed if parsed is not None else Decimal("0")

        val_dec = _round_money(val_dec)
        act_spend[clean_act] = val_dec
        by_currency[curr] = by_currency.get(curr, Decimal("0")) + val_dec
        total_dec += val_dec

    return _round_money(total_dec), act_spend, by_currency


def reconcile_customer_sheet_vs_meta(
    session: Session,
    customer_id: int,
    *,
    period: Optional[str] = None,
    tab_override: Optional[dict[str, Any]] = None,
    save_cache: bool = True,
) -> dict[str, Any]:
    """Đối soát chi tiêu Sheet gửi khách (public_sheet_url / fallback SheetReportSource) ↔ Meta CRM."""
    cust = session.get(Customer, customer_id)
    if cust is None:
        raise ValueError("Không tìm thấy khách hàng")

    target_period = period or datetime.now(VN_TZ).strftime("%Y-%m")
    tab: Optional[dict[str, Any]] = tab_override
    sheet_source = "none"
    sheet_error: Optional[str] = None

    if tab is None and ((cust.public_sheet_url or "").strip() or (cust.sheet_url or "").strip()):
        try:
            direct = read_customer_direct_sheet_tab(cust, period=target_period)
            tab = direct.get("tab")
            sheet_source = "public_sheet_url" if (cust.public_sheet_url or "").strip() else "sheet_url"
        except Exception as exc:
            sheet_error = str(exc)

    if tab is None:
        src = _resolve_active_source(session, None)
        if src is not None:
            snap = latest_snapshot(session, src.id)
            link = session.scalar(
                select(SheetReportCustomerLink).where(
                    SheetReportCustomerLink.source_id == src.id,
                    SheetReportCustomerLink.customer_id == cust.id,
                    SheetReportCustomerLink.active.is_(True),
                )
            )
            if snap and link and isinstance(snap.report, dict):
                for item in snap.report.get("customers") or []:
                    if item.get("sheet_id") == link.sheet_id:
                        tab = item
                        sheet_source = "sheet_report_source"
                        break

    sheet_spend, per_row_sheet = _extract_sheet_spend_from_tab(tab, target_period)
    c4_ids = extract_c4_act_ids_from_tab(tab)

    assigned_accs = session.scalars(
        select(SyncedAdAccount).where(SyncedAdAccount.customer_id == cust.id).order_by(SyncedAdAccount.id)
    ).all()
    assigned_by_act = {a.act_id.replace("act_", "").strip(): a for a in assigned_accs}

    extra_c4 = [cid for cid in c4_ids if cid not in assigned_by_act]
    extra_accs = (
        session.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_(extra_c4))).all()
        if extra_c4
        else []
    )
    all_accs = list(assigned_accs) + [a for a in extra_accs if a.customer_id is None]

    meta_total, act_spend_map, by_currency = _meta_spend_for_accounts(session, assigned_accs, target_period)

    account_details: list[dict[str, Any]] = []
    seen_acts: set[str] = set()
    for acc in all_accs:
        clean_act = acc.act_id.replace("act_", "").strip()
        seen_acts.add(clean_act)
        m_val = act_spend_map.get(clean_act)
        if m_val is None:
            raw_amt = acc.amount_spent if acc.amount_spent is not None else acc.total_spend
            m_val = _round_money(_to_decimal(raw_amt) or Decimal("0"))
        s_val = per_row_sheet.get(clean_act)
        account_details.append({
            "act_id": clean_act,
            "name": acc.name,
            "currency": acc.currency or "VND",
            "status_dot": acc.status_dot,
            "assigned": acc.customer_id == cust.id,
            "in_c4": clean_act in c4_ids,
            "meta_spend": str(m_val),
            "sheet_row_spend": str(s_val) if s_val is not None else None,
        })

    for cid in c4_ids:
        if cid not in seen_acts:
            s_val = per_row_sheet.get(cid)
            account_details.append({
                "act_id": cid,
                "name": f"TKQC {cid} (chưa sync CRM)",
                "currency": "VND",
                "status_dot": "UNKNOWN",
                "assigned": False,
                "in_c4": True,
                "meta_spend": "0",
                "sheet_row_spend": str(s_val) if s_val is not None else None,
            })

    has_meta = bool(assigned_accs)
    if sheet_spend is None and not has_meta:
        discrepancy_status = "NO_DATA"
        discrepancy: Optional[Decimal] = None
    elif sheet_spend is None:
        discrepancy_status = "NO_DATA"
        discrepancy = meta_total
    else:
        discrepancy = _round_money(meta_total - sheet_spend)
        abs_diff = abs(discrepancy)
        pct_ok = sheet_spend > 0 and (abs_diff / sheet_spend) <= Decimal("0.001")
        discrepancy_status = "MATCHED" if (abs_diff <= Decimal("1000") or pct_ok) else "MISMATCH"

    primary_currency = next(iter(by_currency.keys()), "VND") if len(by_currency) == 1 else "VND"
    result = {
        "customer_id": cust.id,
        "customer_name": cust.name,
        "period": target_period,
        "sheet_source": sheet_source,
        "sheet_error": sheet_error,
        "sheet_spend": str(sheet_spend) if sheet_spend is not None else None,
        "meta_spend": str(meta_total),
        "spend_discrepancy": str(discrepancy) if discrepancy is not None else None,
        "discrepancy_status": discrepancy_status,
        "currency": primary_currency,
        "per_currency": {k: str(v) for k, v in by_currency.items()},
        "accounts": account_details,
        "checked_at": datetime.now(VN_TZ).isoformat(),
    }

    if save_cache:
        cache = _load_json_setting(session, _RECON_CACHE_KEY, {})
        if not isinstance(cache, dict):
            cache = {}
        cache[str(cust.id)] = {
            "sheet_spend": result["sheet_spend"],
            "meta_spend": result["meta_spend"],
            "spend_discrepancy": result["spend_discrepancy"],
            "discrepancy_status": discrepancy_status,
            "currency": primary_currency,
            "period": target_period,
            "updated_at": result["checked_at"],
        }
        _save_json_setting(session, _RECON_CACHE_KEY, cache, actor="reconcile")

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
    status = recon["discrepancy_status"]
    diff = recon.get("spend_discrepancy")
    status_line = "Khớp" if status == "MATCHED" else (f"Lệch {diff} {recon['currency']}" if diff is not None else "Chưa đủ dữ liệu")
    lines = [
        f"[ADSOS Backup {now_vn} VN]",
        f"Khách: {recon['customer_name']} ({recon['period']})",
        f"Meta CRM: {recon['meta_spend']} {recon['currency']}",
        f"Sheet Khách: {recon['sheet_spend'] or 'N/A'} {recon['currency']}",
        f"Đối soát: {status_line}",
        "Chi tiết TKQC:",
    ]
    for acc in recon.get("accounts") or []:
        lines.append(f"- act_{acc['act_id']}: {acc['meta_spend']} {acc['currency']} ({acc['status_dot']})")
    return "\n".join(lines)


def _resolve_internal_target(session: Session, cust: Customer) -> tuple[Optional[str], Optional[int], Optional[str]]:
    """Trả về (spreadsheet_id, gid, tab_title) của Sheet Nội bộ; tuyệt đối không dùng public_sheet_url."""
    raw_internal = (cust.internal_sheet_url or "").strip()
    if raw_internal:
        try:
            sid = parse_spreadsheet_url(raw_internal)
            gid = _extract_gid_from_url(raw_internal)
            return sid, gid, (cust.internal_sheet_tab_name or cust.name)
        except Exception:
            pass

    src = _resolve_active_source(session, None)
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
        recon = reconcile_customer_sheet_vs_meta(session, cust.id, period=period, save_cache=True)
        if recon["discrepancy_status"] == "MISMATCH":
            mismatch_count += 1

        sid, gid, tab_title = _resolve_internal_target(session, cust)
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

        # Bảo vệ tuyệt đối: không bao giờ ghi vào public_sheet_url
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
                "accounts": [(a["act_id"], a["meta_spend"]) for a in recon["accounts"]],
            },
            sort_keys=True,
        )
        checksum = hashlib.sha256(checksum_payload.encode("utf-8")).hexdigest()
        is_unchanged = checksums.get(str(cust.id)) == checksum

        escaped_title = tab_title.replace("'", "''")
        target_range = f"'{escaped_title}'!K2:L2"
        note_text = _build_backup_note(recon)

        # Đọc dải ô đích bằng valueRenderOption='FORMULA' để bảo toàn 100% ô công thức '='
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

        checksums[str(cust.id)] = checksum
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
        "total_customers": len(results),
        "written_count": written_count,
        "skipped_unchanged": skipped_unchanged,
        "skipped_no_internal": skipped_no_internal,
        "mismatch_count": mismatch_count,
        "results": results,
    }
