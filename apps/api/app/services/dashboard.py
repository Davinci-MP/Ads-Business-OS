"""Đọc dữ liệu cho Dashboard S5 (chỉ đọc DB; không ghi Sheets, không suy diễn số tiền).

Mọi con số lấy từ snapshot/ledger đã có; không sinh số mới. Checkpoint lấy theo
snapshot is_checkpoint_9h gần nhất.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.services.meta_tokens import build_job_connector
from app.models import (
    AuditLog, AdAccount, AdAccountAssignment, AdAccountSnapshot, Campaign, Customer,
    DriftRecord, RemoteViaCommand, SpendSnapshot, SyncedAdAccount,
)
from app.models.campaign import RECOGNITION_CONFIRMED
from app.models.spend import DATA_UNVERIFIED, DATA_VERIFIED, SOURCE_META_API, SOURCE_META_API_DATED
from app.services import treasury as treasury_service


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _latest_snapshot(session: Session, campaign_id: int) -> SpendSnapshot | None:
    return session.execute(
        select(SpendSnapshot)
        .where(SpendSnapshot.campaign_id == campaign_id, SpendSnapshot.data_status == DATA_VERIFIED)
        .order_by(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _latest_checkpoint(session: Session, campaign_id: int) -> SpendSnapshot | None:
    return session.execute(
        select(SpendSnapshot)
        .where(SpendSnapshot.campaign_id == campaign_id, SpendSnapshot.is_checkpoint_9h.is_(True))
        .order_by(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _latest_drift(session: Session, campaign_id: int) -> DriftRecord | None:
    return session.execute(
        select(DriftRecord)
        .where(DriftRecord.campaign_id == campaign_id)
        .order_by(DriftRecord.computed_at.desc(), DriftRecord.id.desc())
        .limit(1)
    ).scalar_one_or_none()


def _current_customer(session: Session, account_id: int) -> tuple[int | None, str | None, str, int | None]:
    now = datetime.now(timezone.utc)
    rows = session.execute(
        select(AdAccountAssignment)
        .where(
            AdAccountAssignment.ad_account_id == account_id,
            AdAccountAssignment.valid_from <= now,
            or_(AdAccountAssignment.valid_to.is_(None), AdAccountAssignment.valid_to > now),
        )
    ).scalars().all()
    if not rows:
        return None, None, "UNASSIGNED", None
    if len(rows) != 1:
        return None, None, "CONFLICT", None
    row = rows[0]
    customer = session.get(Customer, row.customer_id)
    return customer.id, customer.name, "ASSIGNED", row.id


def overview(session: Session, *, allowed_customer_ids: set[int] | None = None) -> dict[str, Any]:
    if allowed_customer_ids is None:
        customers = session.execute(select(Customer)).scalars().all()
        accounts = session.execute(select(AdAccount)).scalars().all()
        assignments = session.execute(
            select(AdAccountAssignment).where(AdAccountAssignment.valid_to.is_(None))
        ).scalars().all()
        campaigns = session.execute(select(Campaign)).scalars().all()
    else:
        customers = (
            session.execute(select(Customer).where(Customer.id.in_(allowed_customer_ids))).scalars().all()
            if allowed_customer_ids
            else []
        )
        assignments = (
            session.execute(
                select(AdAccountAssignment).where(
                    AdAccountAssignment.valid_to.is_(None),
                    AdAccountAssignment.customer_id.in_(allowed_customer_ids),
                )
            ).scalars().all()
            if allowed_customer_ids
            else []
        )
        assigned_account_ids = {a.ad_account_id for a in assignments}
        accounts = (
            session.execute(select(AdAccount).where(AdAccount.id.in_(assigned_account_ids))).scalars().all()
            if assigned_account_ids
            else []
        )
        campaigns = (
            session.execute(select(Campaign).where(Campaign.customer_id.in_(allowed_customer_ids))).scalars().all()
            if allowed_customer_ids
            else []
        )
    last_sync_query = select(SpendSnapshot.snapshot_at)
    if allowed_customer_ids is not None:
        last_sync_query = last_sync_query.where(SpendSnapshot.campaign_id.in_([c.id for c in campaigns]))
    last_sync = session.execute(last_sync_query.order_by(SpendSnapshot.snapshot_at.desc()).limit(1)).scalar_one_or_none()
    from app.models.ad_account import (
        ACCOUNT_ACTIVE,
        ACCOUNT_DEAD,
        ACCOUNT_RESTRICTED,
        ACCOUNT_REPLACED,
    )

    return {
        "mode": build_job_connector(session).mode,
        "totals": {
            "customers": len(customers),
            "accounts_total": len(accounts),
            "accounts_active": sum(1 for a in accounts if a.status == ACCOUNT_ACTIVE),
            "accounts_restricted": sum(1 for a in accounts if a.status == ACCOUNT_RESTRICTED),
            "accounts_replaced": sum(1 for a in accounts if a.status == ACCOUNT_REPLACED),
            "accounts_dead": sum(1 for a in accounts if a.status == ACCOUNT_DEAD),
            "assignments_active": len(assignments),
            "campaigns_total": len(campaigns),
            "campaigns_confirmed": sum(1 for c in campaigns if c.customer_id is not None),
            "campaigns_need_check": sum(1 for c in campaigns if c.customer_id is None),
        },
        "students": [
            {"id": c.id, "name": c.name, "recon_mode": c.recon_mode, "fee_rate": str(c.fee_rate),
             "budget_alert_threshold_vnd": str(c.budget_alert_threshold_vnd)
             if c.budget_alert_threshold_vnd is not None else None}
            for c in customers
        ],
        "last_sync_at": _iso(last_sync),
    }


def campaign_rows(session: Session) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    campaigns = session.execute(select(Campaign).order_by(Campaign.id)).scalars().all()
    account_map = {a.id: a for a in session.execute(select(AdAccount)).scalars().all()}
    customer_map = {c.id: c.name for c in session.execute(select(Customer)).scalars().all()}
    for campaign in campaigns:
        latest = _latest_snapshot(session, campaign.id)
        checkpoint = _latest_checkpoint(session, campaign.id)
        drift = _latest_drift(session, campaign.id)
        account = account_map.get(campaign.ad_account_id)
        rows.append(
            {
                "campaign_id": campaign.id,
                "meta_campaign_id": campaign.meta_campaign_id,
                "campaign_name": campaign.name,
                "customer_id": campaign.customer_id,
                "customer_name": customer_map.get(campaign.customer_id),
                "ad_account_id": account.meta_ad_account_id if account else None,
                "timezone_name": account.timezone_name if account else None,
                "meta_status": campaign.meta_status,
                "report_period_start": (
                    campaign.report_period_start.isoformat() if campaign.report_period_start else None
                ),
                "report_period_end": (
                    campaign.report_period_end.isoformat() if campaign.report_period_end else None
                ),
                "checkpoint_9h_spend": str(checkpoint.spend_amount) if checkpoint else None,
                "checkpoint_9h_at": _iso(checkpoint.snapshot_at) if checkpoint else None,
                "latest_spend": str(latest.spend_amount) if latest else None,
                "latest_spend_at": _iso(latest.snapshot_at) if latest else None,
                "drift_amount": str(drift.drift_amount) if drift else None,
                "recognition_status": campaign.recognition_status,
                "unverified": session.execute(
                    select(SpendSnapshot.id)
                    .where(SpendSnapshot.campaign_id == campaign.id, SpendSnapshot.data_status == DATA_UNVERIFIED)
                    .limit(1)
                ).scalar_one_or_none() is not None,
                "updated_at": _iso(latest.snapshot_at) if latest else None,
            }
        )
    return rows


def account_rows(session: Session) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for account in session.execute(select(AdAccount).order_by(AdAccount.id)).scalars().all():
        customer_id, customer_name, assignment_status, current_assignment_id = _current_customer(session, account.id)
        history = session.execute(
            select(AdAccountAssignment)
            .where(AdAccountAssignment.ad_account_id == account.id)
            .order_by(AdAccountAssignment.valid_from.desc())
        ).scalars().all()
        replaced_by = session.get(AdAccount, account.replaced_by_id) if account.replaced_by_id else None
        rows.append(
            {
                "account_id": account.id,
                "allow_violated_accounts": account.allow_violated_accounts,
                "meta_ad_account_id": account.meta_ad_account_id,
                "name": account.name,
                "business_manager_id": account.business_manager_id,
                "timezone_name": account.timezone_name,
                "status": account.status,
                "restricted_at": _iso(account.restricted_at),
                "purchase_cost": str(account.purchase_cost) if account.purchase_cost is not None else None,
                "customer_id": customer_id,
                "customer_name": customer_name,
                "assignment_status": assignment_status,
                "current_assignment_id": current_assignment_id,
                "replaced_by": replaced_by.meta_ad_account_id if replaced_by else None,
                "assignment_history": [
                    {
                        "customer_id": h.customer_id,
                        "customer_name": customer_map_name(session, h.customer_id),
                        "valid_from": _iso(h.valid_from),
                        "valid_to": _iso(h.valid_to),
                    }
                    for h in history
                ],
            }
        )
    from app.services.customer_campaign_spend import uses_campaign_spend, member_ids
    for synced in session.scalars(select(SyncedAdAccount)):
        if not uses_campaign_spend(session, synced):
            continue
        clean = synced.act_id.removeprefix("act_")
        base = next((r for r in rows if r["meta_ad_account_id"].removeprefix("act_") == clean), None)
        if base is None:
            continue
        rows.remove(base)
        for cid in sorted(member_ids(synced)):
            rows.append({**base, "customer_id": cid, "customer_name": customer_map_name(session, cid),
                         "assignment_status": "ASSIGNED", "shared_account": True,
                         "assignment_history": [h for h in base["assignment_history"] if h["customer_id"] == cid]})
    return rows


def customer_map_name(session: Session, customer_id: int) -> str | None:
    customer = session.get(Customer, customer_id)
    return customer.name if customer else None


def system_rows(session: Session) -> dict[str, Any]:
    last_sync = session.execute(
        select(SpendSnapshot.snapshot_at).order_by(SpendSnapshot.snapshot_at.desc()).limit(1)
    ).scalar_one_or_none()
    api_errors = session.execute(
        select(AuditLog)
        .where(AuditLog.action == "spend_api_error")
        .order_by(AuditLog.created_at.desc())
        .limit(10)
    ).scalars().all()
    missed = session.execute(
        select(AuditLog)
        .where(AuditLog.action == "checkpoint_missed")
        .order_by(AuditLog.created_at.desc())
        .limit(10)
    ).scalars().all()
    campaigns = session.execute(select(Campaign)).scalars().all()
    unverified = session.execute(
        select(SpendSnapshot).where(SpendSnapshot.data_status == DATA_UNVERIFIED)
        .order_by(SpendSnapshot.snapshot_at.desc())
        .limit(20)
    ).scalars().all()
    campaign_names = {c.id: c.meta_campaign_id for c in campaigns}
    return {
        "mode": build_job_connector(session).mode,
        "last_sync_at": _iso(last_sync),
        "api_errors": [
            {
                "entity": e.entity_id,
                "detail": e.detail.get("error") if e.detail else None,
                "at": _iso(e.created_at),
            }
            for e in api_errors
        ],
        "missed_checkpoints": [
            {
                "at": (e.detail or {}).get("checkpoint_at") or _iso(e.created_at),
            }
            for e in missed
        ],
        "campaigns_need_verification": [
            {"meta_campaign_id": c.meta_campaign_id, "name": c.name, "status": c.recognition_status}
            for c in campaigns
            if c.customer_id is None
        ],
        "unverified_snapshots": [
            {
                "meta_campaign_id": campaign_names.get(s.campaign_id, str(s.campaign_id)),
                "snapshot_at": _iso(s.snapshot_at),
                "spend_amount": str(s.spend_amount),
            }
            for s in unverified
        ],
    }


def _round_money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _sheet_spend_by_act_for_periods(
    session: Session,
    periods: list[str],
    range_start: date | None = None,
    range_end: date | None = None,
    fx_rates: dict[str, float] | None = None,
) -> dict[str, Decimal]:
    """Đọc nhanh chi tiêu VND theo từng act_id (số thuần) từ SheetReportSnapshot, hỗ trợ forward-fill ngày merge & ưu tiên cột F (VND)."""
    import re as _re
    from app.models.sheet_reports import SheetReportSnapshot, SheetReportSource
    from app.services.customer_sheets import extract_act_ids_from_cell, parse_flexible_sheet_date
    from app.services.spend_reconciliation import _extract_sheet_spend_from_tab, _to_decimal

    out: dict[str, Decimal] = {}
    start_iso = range_start.isoformat() if range_start else None
    end_iso = range_end.isoformat() if range_end else None
    rates = fx_rates or {}

    def _row_spend_vnd(r: dict[str, Any], col_map: dict[str, Any]) -> Decimal | None:
        direct_vnd = _to_decimal(r.get("spend_vnd"))
        if direct_vnd is not None:
            return direct_vnd
        cell_by_col: dict[str, Any] = {}
        for cell in r.get("cells") or []:
            addr = str(cell.get("address") or "")
            m_col = _re.match(r"^([A-Z]+)", addr)
            if m_col:
                cell_by_col[m_col.group(1).upper()] = cell.get("value")

        # Ưu tiên cột VND (mapping hoặc cột F) trước cột USD (E)
        vnd_col = str(col_map.get("spend_vnd") or "F").upper()
        for col in (vnd_col, "F", "G"):
            cand = _to_decimal(cell_by_col.get(col))
            if cand is not None:
                return cand

        # Chỉ fallback sang cột USD (E) hoặc spend_original khi cột VND trống, và nhân tỷ giá sang VND
        usd_col = str(col_map.get("spend_original") or "E").upper()
        usd_cand = _to_decimal(r.get("spend")) or _to_decimal(cell_by_col.get(usd_col))
        if usd_cand is not None:
            curr = str(r.get("account_currency") or cell_by_col.get("B") or "USD").strip().upper()
            if curr == "VND":
                return usd_cand
            rate = rates.get(curr)
            if rate is not None and Decimal(str(rate)) > 0:
                return usd_cand * Decimal(str(rate))
        return None

    for period in periods:
        default_year = int(period[:4]) if len(period) >= 4 and period[:4].isdigit() else None
        src = session.scalar(
            select(SheetReportSource)
            .where(SheetReportSource.period == period, SheetReportSource.active.is_(True))
            .order_by(SheetReportSource.id.desc())
            .limit(1)
        )
        if src is None:
            continue
        snap = session.scalar(
            select(SheetReportSnapshot)
            .where(SheetReportSnapshot.source_id == src.id)
            .order_by(SheetReportSnapshot.id.desc())
            .limit(1)
        )
        if not snap or not isinstance(snap.report, dict):
            continue
        for tab in snap.report.get("customers") or []:
            if not isinstance(tab, dict):
                continue
            col_map = tab.get("column_mapping") or {}
            raw_rows = [r for r in (tab.get("account_rows") or []) if isinstance(r, dict)]
            rows = sorted(raw_rows, key=lambda r: int(r.get("row_number") or 0))

            # Forward-fill ngày bị merge (A4:A7) nếu snapshot cũ chưa fill sẵn business_date
            current_date: str | None = None
            resolved_rows: list[tuple[str | None, dict[str, Any]]] = []
            for r in rows:
                cell_a = None
                for cell in r.get("cells") or []:
                    if str(cell.get("address") or "").upper().startswith("A") and str(cell.get("address") or "")[1:].isdigit():
                        cell_a = cell.get("value")
                        break
                parsed_d = parse_flexible_sheet_date(r.get("business_date") or cell_a, default_year=default_year)
                row_acts = extract_act_ids_from_cell(r.get("account_id"))
                if parsed_d:
                    current_date = parsed_d
                    resolved_rows.append((parsed_d, r))
                elif row_acts:
                    resolved_rows.append((current_date, r))
                else:
                    current_date = None
                    resolved_rows.append((None, r))

            has_dated_rows = any(d is not None for d, _ in resolved_rows)
            if has_dated_rows and start_iso and end_iso:
                for row_iso, r in resolved_rows:
                    if not row_iso or row_iso < start_iso or row_iso > end_iso:
                        continue
                    row_acts = extract_act_ids_from_cell(r.get("account_id"))
                    if not row_acts:
                        continue
                    val = _row_spend_vnd(r, col_map)
                    if val is not None and len(row_acts) == 1:
                        out[row_acts[0]] = out.get(row_acts[0], Decimal("0")) + _round_money(val)
            else:
                _tab_total, per_row, _acts = _extract_sheet_spend_from_tab(tab, period)
                for plain_act, val in per_row.items():
                    out[plain_act] = out.get(plain_act, Decimal("0")) + val
    return out


def operational_dashboard(
    session: Session,
    date_from: date | None = None,
    date_to: date | None = None,
    target_date: date | None = None,
    now: datetime | None = None,
    force_refresh: bool = False,
    allowed_customer_ids: set[int] | None = None,
    include_treasury: bool = True,
) -> dict[str, Any]:
    """Dashboard vận hành chỉ dùng TKQC đang gán cho khách hàng hoạt động và đóng băng ngày quá khứ."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    vn_tz = ZoneInfo("Asia/Ho_Chi_Minh")
    current_vn = current.astimezone(vn_tz)
    today = current_vn.date()
    selected_date = date_to or target_date or date_from or today
    range_end = date_to or target_date or date_from or today
    range_start = date_from or target_date or date_to or today
    if range_start > range_end:
        range_start, range_end = range_end, range_start

    is_past_range = range_end < today
    from app.models.shared_account import AccountCustomerLink, CampaignSpendBatch
    has_shared_history = (session.scalar(select(AccountCustomerLink.id).limit(1)) is not None
                          or session.scalar(select(CampaignSpendBatch.id).limit(1)) is not None)
    frozen_key = f"dashboard_frozen:v3:{range_start.isoformat()}:{range_end.isoformat()}"
    if is_past_range and not force_refresh and allowed_customer_ids is None and not has_shared_history:
        from app.services.spend_reconciliation import _load_json_setting

        frozen = _load_json_setting(session, frozen_key, None)
        if isinstance(frozen, dict) and "metrics" in frozen:
            return {**frozen, "frozen_cache": True}
    includes_today = range_start <= today <= range_end
    start = date_from
    end = range_end

    month_start_date = date(range_start.year, range_start.month, 1)
    if range_end.month == 12:
        month_end_date = date(range_end.year + 1, 1, 1)
    else:
        month_end_date = date(range_end.year, range_end.month + 1, 1)
    month_start_utc = datetime.combine(month_start_date, time.min, tzinfo=vn_tz).astimezone(timezone.utc)
    month_end_utc = datetime.combine(month_end_date, time.min, tzinfo=vn_tz).astimezone(timezone.utc)

    from app.services.customer_campaign_spend import scoped_account_pairs, uses_campaign_spend, customer_campaign_spend, member_ids
    all_assigned_pairs = scoped_account_pairs(session, allowed_customer_ids)
    split_account_ids = {a.id for a, _ in all_assigned_pairs if uses_campaign_spend(session, a)}

    account_map = {account.id: account for account in session.scalars(select(AdAccount)).all()}
    act_to_ad_account_id = {
        account.meta_ad_account_id.replace("act_", "").strip(): account.id
        for account in account_map.values()
    }

    # Xác định tập TKQC có phát sinh chi tiêu (SpendSnapshot > 0) trong tháng của selected_date bằng 1 query DISTINCT
    month_active_ad_account_ids: set[int] = set(
        session.scalars(
            select(Campaign.ad_account_id)
            .join(SpendSnapshot, SpendSnapshot.campaign_id == Campaign.id)
            .where(
                Campaign.recognition_status == RECOGNITION_CONFIRMED,
                SpendSnapshot.data_status == DATA_VERIFIED,
                SpendSnapshot.spend_amount > 0,
                or_(
                    (Campaign.report_period_end >= month_start_date) & (Campaign.report_period_end < month_end_date),
                    (SpendSnapshot.snapshot_at >= month_start_utc) & (SpendSnapshot.snapshot_at < month_end_utc),
                ),
            )
            .distinct()
        ).all()
    )

    assigned_pairs: list[tuple[SyncedAdAccount, Customer]] = []
    for account, customer in all_assigned_pairs:
        clean_act = account.act_id.replace("act_", "").strip()
        ad_acc_id = act_to_ad_account_id.get(clean_act)
        is_live = (account.account_status == 1) or (str(account.status_dot or "").upper() == "LIVE")
        has_month_snap = ad_acc_id is not None and ad_acc_id in month_active_ad_account_ids
        if is_live or has_month_snap or account.id in split_account_ids:
            assigned_pairs.append((account, customer))

    synced_by_act = {
        account.act_id.replace("act_", "").strip(): (account, customer)
        for account, customer in assigned_pairs
    }
    physical_accounts = {a.id: a for a, _ in assigned_pairs}

    def add_money(bucket: dict[str, Decimal], currency: str, value: Decimal) -> None:
        bucket[currency] = bucket.get(currency, Decimal("0")) + value

    threshold_by_currency: dict[str, Decimal] = {}
    threshold_limit_by_currency: dict[str, Decimal] = {}
    debt_threshold_accounts: list[dict[str, Any]] = []
    seen_physical = set()
    for account, customer in assigned_pairs:
        if account.id in seen_physical:
            continue
        seen_physical.add(account.id)
        if allowed_customer_ids is not None and not member_ids(account).issubset(allowed_customer_ids):
            continue  # Account-wide balance is not a customer's allocated budget.
        currency = (account.currency or "").upper()
        if not currency:
            continue
        balance = Decimal(str(account.balance or 0))
        if balance > 0:
            add_money(threshold_by_currency, currency, balance)
        t_limit = Decimal(str(account.threshold_amount or account.threshold or 0))
        if t_limit > 0:
            add_money(threshold_limit_by_currency, currency, t_limit)
        ratio = float(balance / t_limit) if t_limit > 0 else 0.0
        debt_threshold_accounts.append({
            "meta_ad_account_id": str(account.act_id or "").replace("act_", "").strip(),
            "name": account.name or "",
            "customer_id": customer.id,
            "customer_name": customer.name,
            "currency": currency,
            "balance": str(balance),
            "threshold_amount": str(t_limit),
            "funding_source_summary": getattr(account, "funding_source_summary", None) or getattr(account, "card_display", None) or "Chưa gắn thẻ",
            "account_status": account.account_status,
            "is_prepay_account": bool(getattr(account, "is_prepay_account", False)),
            "_ratio": ratio,
            "_bal": float(balance),
        })
    debt_threshold_accounts.sort(key=lambda r: (r["_ratio"], r["_bal"]), reverse=True)
    for r in debt_threshold_accounts:
        r.pop("_ratio", None)
        r.pop("_bal", None)

    campaigns_query = select(Campaign).where(
        Campaign.recognition_status == RECOGNITION_CONFIRMED,
        Campaign.report_period_end.isnot(None),
    )
    if start is not None:
        campaigns_query = campaigns_query.where(Campaign.report_period_end >= start)
    if end is not None:
        campaigns_query = campaigns_query.where(Campaign.report_period_end <= end)

    chart: dict[str, dict[str, dict[str, Decimal]]] = {}
    today_spend: dict[str, Decimal] = {}
    today_fee: dict[str, Decimal] = {}
    top_accounts: dict[tuple[str, str], dict[str, Any]] = {}
    breakdown_map: dict[tuple[str, str], dict[str, Any]] = {}
    dated_today_acts: set[str] = set()
    from app.services.app_settings import get_customer_fee_for_month, get_fx_rates_for_month

    for campaign in session.scalars(campaigns_query.order_by(Campaign.report_period_end, Campaign.id)).all():
        if str(campaign.meta_campaign_id or "").startswith("monthly_sync_"):
            continue
        ad_account = account_map.get(campaign.ad_account_id)
        if ad_account is None:
            continue
        clean_act = ad_account.meta_ad_account_id.replace("act_", "").strip()
        assigned = synced_by_act.get(clean_act)
        if assigned is None:
            continue
        synced, customer = assigned
        if synced.id in split_account_ids:
            continue
        if campaign.customer_id != customer.id:
            continue
        snapshot = session.scalar(select(SpendSnapshot).where(
            SpendSnapshot.campaign_id == campaign.id,
            SpendSnapshot.data_status == DATA_VERIFIED,
            SpendSnapshot.source.in_([SOURCE_META_API, SOURCE_META_API_DATED]),
        ).order_by(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc()).limit(1))
        if snapshot is None:
            continue
        if (campaign.meta_campaign_id.startswith("daily_sync_") and campaign.report_period_end == today
                and snapshot.source != SOURCE_META_API_DATED):
            continue  # Legacy account-day rows have no verified Meta date provenance.
        currency = (snapshot.currency or synced.currency or "").upper()
        spend = Decimal(snapshot.spend_amount)
        fee_rate = (
            Decimal(str(synced.service_fee_rate))
            if synced.service_fee_rate is not None
            else get_customer_fee_for_month(session, customer.id, campaign.report_period_end.strftime("%Y-%m"), customer.fee_rate)
        )
        fee = spend * fee_rate
        business_date = campaign.report_period_end.isoformat()
        day = chart.setdefault(business_date, {"spend": {}, "fee": {}})
        add_money(day["spend"], currency, spend)
        add_money(day["fee"], currency, fee)
        if range_start <= campaign.report_period_end <= range_end:
            if campaign.report_period_end == today:
                if snapshot.source == SOURCE_META_API_DATED:
                    dated_today_acts.add(clean_act)
            add_money(today_spend, currency, spend)
            add_money(today_fee, currency, fee)
            key = (clean_act, currency)
            row = top_accounts.setdefault(key, {
                "act_id": clean_act,
                "account_name": synced.name,
                "customer_name": customer.name,
                "currency": currency,
                "spend": Decimal("0"),
            })
            row["spend"] += spend
            b_row = breakdown_map.setdefault(key, {
                "customer_id": customer.id,
                "customer_name": customer.name,
                "meta_ad_account_id": clean_act,
                "account_name": synced.name or clean_act,
                "currency": currency,
                "spend_native": Decimal("0"),
                "fee_native": Decimal("0"),
                "fee_rate": fee_rate,
            })
            b_row["spend_native"] += spend
            b_row["fee_native"] += fee

    split_errors = []
    for synced, customer in assigned_pairs:
        if synced.id not in split_account_ids:
            continue
        split = customer_campaign_spend(session, synced, customer.id, range_start, min(range_end, today))
        if not split.complete or split.unassigned:
            split_errors.append(synced.act_id)
        for business_date, amounts in split.by_day.items():
            fee_rate = get_customer_fee_for_month(session, customer.id, business_date.strftime("%Y-%m"), customer.fee_rate)
            for currency, spend in amounts.items():
                fee = spend * fee_rate
                day = chart.setdefault(business_date.isoformat(), {"spend": {}, "fee": {}})
                add_money(day["spend"], currency, spend)
                add_money(day["fee"], currency, fee)
                add_money(today_spend, currency, spend)
                add_money(today_fee, currency, fee)
                key = (synced.act_id, currency, customer.id)
                row = top_accounts.setdefault(key, {"act_id": synced.act_id, "account_name": synced.name,
                    "customer_name": customer.name, "currency": currency, "spend": Decimal("0")})
                row["spend"] += spend
                row = breakdown_map.setdefault(key, {"customer_id": customer.id, "customer_name": customer.name,
                    "meta_ad_account_id": synced.act_id, "account_name": synced.name, "currency": currency,
                    "spend_native": Decimal("0"), "fee_native": Decimal("0"), "fee_rate": fee_rate})
                row["spend_native"] += spend
                row["fee_native"] += fee
        if today in split.by_day:
            dated_today_acts.add(synced.act_id.removeprefix("act_"))

    # Raw spend_today is an unversioned asset cache; only dated snapshots enter totals.
    unverified_today = list(set(split_errors))
    if includes_today:
        for synced, _ in assigned_pairs:
            stamp = synced.last_report_synced_at
            fresh = stamp and (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(vn_tz).date() == today
            clean_act = synced.act_id.replace("act_", "").strip()
            if synced.spend_today is not None and (not fresh or clean_act not in dated_today_acts):
                unverified_today.append(clean_act)

    # Quy đổi spend_breakdown_accounts sang VND (Decimal + ROUND_HALF_UP) & đối chiếu nhanh Sheet
    periods: list[str] = []
    cur_y, cur_m = range_start.year, range_start.month
    while (cur_y, cur_m) <= (range_end.year, range_end.month):
        periods.append(f"{cur_y:04d}-{cur_m:02d}")
        if cur_m == 12:
            cur_y, cur_m = cur_y + 1, 1
        else:
            cur_m += 1
    fx_rates = get_fx_rates_for_month(session, range_end.strftime("%Y-%m"))
    sheet_by_act = _sheet_spend_by_act_for_periods(
        session,
        periods,
        range_start=range_start,
        range_end=range_end,
        fx_rates=fx_rates,
    )

    spend_breakdown_accounts: list[dict[str, Any]] = []
    for b_row in breakdown_map.values():
        curr = b_row["currency"]
        s_native = b_row["spend_native"]
        f_native = b_row["fee_native"]
        if curr == "VND":
            spend_vnd: Decimal | None = _round_money(s_native)
            fee_vnd: Decimal | None = _round_money(f_native)
        else:
            rate = fx_rates.get(curr)
            if rate is not None and Decimal(str(rate)) > 0:
                rate_dec = Decimal(str(rate))
                spend_vnd = _round_money(s_native * rate_dec)
                fee_vnd = _round_money(f_native * rate_dec)
            else:
                spend_vnd = None
                fee_vnd = None

        shared_acts = {a.act_id for a, _ in assigned_pairs if a.id in split_account_ids}
        sheet_val = None if b_row["meta_ad_account_id"] in shared_acts else sheet_by_act.get(b_row["meta_ad_account_id"])
        sheet_vnd = _round_money(sheet_val) if sheet_val is not None else None
        diff_vnd = (
            _round_money(spend_vnd - sheet_vnd)
            if (spend_vnd is not None and sheet_vnd is not None)
            else None
        )
        spend_breakdown_accounts.append({
            "customer_id": b_row["customer_id"],
            "customer_name": b_row["customer_name"],
            "meta_ad_account_id": b_row["meta_ad_account_id"],
            "account_name": b_row["account_name"],
            "currency": curr,
            "spend_native": str(s_native),
            "spend_vnd": str(spend_vnd) if spend_vnd is not None else None,
            "service_fee_vnd": str(fee_vnd) if fee_vnd is not None else None,
            "fee_rate": str(b_row["fee_rate"]),
            "sheet_spend_vnd": str(sheet_vnd) if sheet_vnd is not None else None,
            "diff_vnd": str(diff_vnd) if diff_vnd is not None else None,
            "_sort_vnd": float(spend_vnd if spend_vnd is not None else s_native),
        })
    spend_breakdown_accounts.sort(key=lambda item: item["_sort_vnd"], reverse=True)
    for item in spend_breakdown_accounts:
        item.pop("_sort_vnd", None)

    day_start_vn = datetime.combine(today, time.min, tzinfo=vn_tz)
    day_end_vn = datetime.combine(today, time.max, tzinfo=vn_tz)
    day_start_utc = day_start_vn.astimezone(timezone.utc)
    day_end_utc = day_end_vn.astimezone(timezone.utc)
    disabled_today = 0
    for account in physical_accounts.values():
        snapshots = session.scalars(select(AdAccountSnapshot).where(
            AdAccountSnapshot.act_id == account.act_id,
            AdAccountSnapshot.snapshot_at <= day_end_utc,
        ).order_by(AdAccountSnapshot.snapshot_at, AdAccountSnapshot.id)).all()
        previous_status: str | None = None
        transitioned = False
        for snapshot in snapshots:
            status = (snapshot.status_dot or "").upper()
            if snapshot.snapshot_at >= day_start_utc and status == "DIE" and previous_status not in (None, "DIE"):
                transitioned = True
                break
            previous_status = status
        if transitioned:
            disabled_today += 1

    treasury = treasury_service.get_treasury_summary(session) if include_treasury else {
        "breakdown": {
            "binance": {"total_usdt": "0.00", "accounts_count": 0},
            "pingpong": {"total_usd": "0.00", "accounts_count": 0},
        }
    }
    commands_query = select(RemoteViaCommand).where(
        RemoteViaCommand.status.in_(("PENDING", "RUNNING", "PROCESSING", "COMPLETED")),
    )
    if allowed_customer_ids is not None:
        scoped_acts = [a.act_id.removeprefix("act_") for a in physical_accounts.values() if member_ids(a).issubset(allowed_customer_ids)]
        allowed_acts = scoped_acts + [f"act_{a}" for a in scoped_acts]
        commands = (
            session.scalars(
                commands_query.where(RemoteViaCommand.act_id.in_(allowed_acts))
                .order_by(RemoteViaCommand.created_at.desc(), RemoteViaCommand.id.desc())
                .limit(10)
            ).all()
            if allowed_acts
            else []
        )
    else:
        commands = session.scalars(
            commands_query.order_by(RemoteViaCommand.created_at.desc(), RemoteViaCommand.id.desc()).limit(10)
        ).all()
    meta_mode = build_job_connector(session).mode

    from sqlalchemy import func
    from app.models.telegram import TelegramMessage

    allowed_customers_query = select(Customer).where(Customer.allow_bot_inbox.is_(True), Customer.is_active.is_(True))
    if allowed_customer_ids is not None:
        allowed_customers = (
            session.scalars(allowed_customers_query.where(Customer.id.in_(allowed_customer_ids))).all()
            if allowed_customer_ids
            else []
        )
    else:
        allowed_customers = session.scalars(allowed_customers_query).all()
    allowed_cust_map = {c.id: c for c in allowed_customers}
    allowed_ids = list(allowed_cust_map.keys())

    recent_inbound_all = (
        session.scalars(
            select(TelegramMessage)
            .where(
                TelegramMessage.direction == "INBOUND",
                TelegramMessage.customer_id.in_(allowed_ids),
            )
            .order_by(TelegramMessage.created_at.desc(), TelegramMessage.id.desc())
            .limit(100)
        ).all()
        if allowed_ids
        else []
    )
    unread_by_cust: dict[int, int] = {}
    if allowed_ids:
        for cid_val, cnt_val in session.execute(
            select(TelegramMessage.customer_id, func.count(TelegramMessage.id))
            .where(
                TelegramMessage.direction == "INBOUND",
                TelegramMessage.customer_id.in_(allowed_ids),
                TelegramMessage.is_read.is_(False),
            )
            .group_by(TelegramMessage.customer_id)
        ).all():
            if cid_val is not None:
                unread_by_cust[int(cid_val)] = int(cnt_val or 0)

    # Gom nhóm 1 khách hàng = 1 dòng gọn (hiển thị tin nhắn mới nhất của từng khách)
    grouped_items: list[dict[str, Any]] = []
    seen_cust_ids: set[int] = set()
    for m in recent_inbound_all:
        if m.customer_id is None or m.customer_id in seen_cust_ids:
            continue
        seen_cust_ids.add(m.customer_id)
        cust_obj = allowed_cust_map.get(m.customer_id)
        cust_unread = unread_by_cust.get(m.customer_id, 0)
        grouped_items.append({
            "id": m.id,
            "chat_id": m.chat_id,
            "username": m.username or (cust_obj.telegram_username if cust_obj else None),
            "customer_id": m.customer_id,
            "customer_name": cust_obj.name if cust_obj else None,
            "text": m.text,
            "is_read": cust_unread == 0,
            "unread_count": cust_unread,
            "created_at": _iso(m.created_at),
        })
        if len(grouped_items) >= 20:
            break

    unread_count = sum(unread_by_cust.values())

    result = {
        "business_date": selected_date.isoformat(),
        "selected_date": selected_date.isoformat(),
        "date_from": range_start.isoformat(),
        "date_to": range_end.isoformat(),
        "frozen_cache": False,
        "spend_data_status": "UNVERIFIED" if unverified_today else "VERIFIED",
        "unverified_today_accounts": unverified_today,
        "meta_mode": meta_mode,
        "metrics": {
            "today_spend_by_currency": {key: str(value) for key, value in sorted(today_spend.items())},
            "debt_threshold_by_currency": {key: str(value) for key, value in sorted(threshold_by_currency.items())},
            "threshold_limit_by_currency": {key: str(value) for key, value in sorted(threshold_limit_by_currency.items())},
            "total_balance_by_currency": {key: str(value) for key, value in sorted(threshold_by_currency.items())},
            "total_threshold_by_currency": {key: str(value) for key, value in sorted(threshold_limit_by_currency.items())},
            "active_accounts": sum(1 for account in physical_accounts.values() if account.status_dot == "LIVE"),
            "disabled_today": disabled_today,
            "fee_by_currency": {key: str(value) for key, value in sorted(today_fee.items())},
            "assigned_accounts": len(physical_accounts),
            "warning_accounts": sum(1 for account in physical_accounts.values() if account.status_dot == "WARNING"),
            "binance_usdt": treasury["breakdown"]["binance"]["total_usdt"],
            "pingpong_usd": treasury["breakdown"]["pingpong"]["total_usd"],
            "binance_accounts": treasury["breakdown"]["binance"]["accounts_count"],
            "pingpong_accounts": treasury["breakdown"]["pingpong"]["accounts_count"],
        },
        "chart": {
            "chart_rows": [
                {
                    "business_date": business_date,
                    "meta_by_currency": {key: str(value) for key, value in sorted(values["spend"].items())},
                    "fee_by_currency": {key: str(value) for key, value in sorted(values["fee"].items())},
                }
                for business_date, values in sorted(chart.items())
            ],
            "rows": [],
            "meta_mode": meta_mode,
            "meta_source_label": "META_API_VERIFIED",
        },
        "top_accounts": [
            {**row, "spend": str(row["spend"])}
            for row in sorted(top_accounts.values(), key=lambda item: item["spend"], reverse=True)
        ],
        "debt_threshold_accounts": debt_threshold_accounts,
        "spend_breakdown_accounts": spend_breakdown_accounts,
        "commands": [
            {
                "id": command.id,
                "command": command.command_type,
                "target_account": command.act_id,
                "status": command.status,
                "created_at": _iso(command.created_at),
            }
            for command in commands
        ],
        "recent_telegram_messages": {
            "unread_count": int(unread_count),
            "items": grouped_items,
        },
    }
    if is_past_range and allowed_customer_ids is None:
        from app.services.spend_reconciliation import _save_json_setting

        _save_json_setting(session, frozen_key, result, actor="dashboard_freeze")
    return result
