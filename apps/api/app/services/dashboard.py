"""Đọc dữ liệu cho Dashboard S5 (chỉ đọc DB; không ghi Sheets, không suy diễn số tiền).

Mọi con số lấy từ snapshot/ledger đã có; không sinh số mới. Checkpoint lấy theo
snapshot is_checkpoint_9h gần nhất.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.services.meta_tokens import job_connector_mode
from app.models import (
    AuditLog, AdAccount, AdAccountAssignment, AdAccountSnapshot, Campaign, Customer,
    DriftRecord, RemoteViaCommand, SpendSnapshot, SyncedAdAccount,
)
from app.models.campaign import RECOGNITION_CONFIRMED
from app.models.spend import DATA_UNVERIFIED, DATA_VERIFIED, SOURCE_META_API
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


def overview(session: Session) -> dict[str, Any]:
    customers = session.execute(select(Customer)).scalars().all()
    accounts = session.execute(select(AdAccount)).scalars().all()
    assignments = session.execute(
        select(AdAccountAssignment).where(AdAccountAssignment.valid_to.is_(None))
    ).scalars().all()
    campaigns = session.execute(select(Campaign)).scalars().all()
    last_sync = session.execute(
        select(SpendSnapshot.snapshot_at).order_by(SpendSnapshot.snapshot_at.desc()).limit(1)
    ).scalar_one_or_none()
    from app.models.ad_account import (
        ACCOUNT_ACTIVE,
        ACCOUNT_DEAD,
        ACCOUNT_RESTRICTED,
        ACCOUNT_REPLACED,
    )

    return {
        "mode": job_connector_mode(session),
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
    campaigns = session.execute(select(Campaign).order_by(Campaign.id)).scalars().all()
    if not campaigns:
        return []
    campaign_ids = [c.id for c in campaigns]
    account_map = {a.id: a for a in session.execute(select(AdAccount)).scalars().all()}
    customer_map = {c.id: c.name for c in session.execute(select(Customer)).scalars().all()}

    latest_rn = func.row_number().over(
        partition_by=SpendSnapshot.campaign_id,
        order_by=(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc()),
    ).label("rn")
    latest_sub = select(SpendSnapshot.id.label("sid"), latest_rn).where(
        SpendSnapshot.campaign_id.in_(campaign_ids),
        SpendSnapshot.data_status == DATA_VERIFIED,
    ).subquery()
    latest_map = {
        s.campaign_id: s
        for s in session.scalars(select(SpendSnapshot).join(latest_sub, SpendSnapshot.id == latest_sub.c.sid).where(latest_sub.c.rn == 1)).all()
    }

    ckpt_rn = func.row_number().over(
        partition_by=SpendSnapshot.campaign_id,
        order_by=(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc()),
    ).label("rn")
    ckpt_sub = select(SpendSnapshot.id.label("sid"), ckpt_rn).where(
        SpendSnapshot.campaign_id.in_(campaign_ids),
        SpendSnapshot.is_checkpoint_9h.is_(True),
    ).subquery()
    ckpt_map = {
        s.campaign_id: s
        for s in session.scalars(select(SpendSnapshot).join(ckpt_sub, SpendSnapshot.id == ckpt_sub.c.sid).where(ckpt_sub.c.rn == 1)).all()
    }

    drift_rn = func.row_number().over(
        partition_by=DriftRecord.campaign_id,
        order_by=(DriftRecord.computed_at.desc(), DriftRecord.id.desc()),
    ).label("rn")
    drift_sub = select(DriftRecord.id.label("did"), drift_rn).where(
        DriftRecord.campaign_id.in_(campaign_ids)
    ).subquery()
    drift_map = {
        d.campaign_id: d
        for d in session.scalars(select(DriftRecord).join(drift_sub, DriftRecord.id == drift_sub.c.did).where(drift_sub.c.rn == 1)).all()
    }

    unverified_ids = set(session.scalars(
        select(SpendSnapshot.campaign_id)
        .where(SpendSnapshot.campaign_id.in_(campaign_ids), SpendSnapshot.data_status == DATA_UNVERIFIED)
        .distinct()
    ).all())

    rows: list[dict[str, Any]] = []
    for campaign in campaigns:
        latest = latest_map.get(campaign.id)
        checkpoint = ckpt_map.get(campaign.id)
        drift = drift_map.get(campaign.id)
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
                "unverified": campaign.id in unverified_ids,
                "updated_at": _iso(latest.snapshot_at) if latest else None,
            }
        )
    return rows


def account_rows(session: Session) -> list[dict[str, Any]]:
    accounts = session.execute(select(AdAccount).order_by(AdAccount.id)).scalars().all()
    if not accounts:
        return []
    account_by_id = {a.id: a for a in accounts}
    customer_map = {c.id: c.name for c in session.execute(select(Customer)).scalars().all()}
    now = datetime.now(timezone.utc)
    all_assignments = session.execute(
        select(AdAccountAssignment).order_by(AdAccountAssignment.valid_from.desc())
    ).scalars().all()
    history_by_account: dict[int, list[AdAccountAssignment]] = {}
    for h in all_assignments:
        history_by_account.setdefault(h.ad_account_id, []).append(h)

    rows: list[dict[str, Any]] = []
    for account in accounts:
        history = history_by_account.get(account.id, [])
        active = [
            h for h in history
            if h.valid_from <= now and (h.valid_to is None or h.valid_to > now)
        ]
        if not active:
            customer_id, customer_name, assignment_status, current_assignment_id = None, None, "UNASSIGNED", None
        elif len(active) != 1:
            customer_id, customer_name, assignment_status, current_assignment_id = None, None, "CONFLICT", None
        else:
            row = active[0]
            customer_id = row.customer_id
            customer_name = customer_map.get(row.customer_id)
            assignment_status = "ASSIGNED"
            current_assignment_id = row.id
        replaced_by = account_by_id.get(account.replaced_by_id) if account.replaced_by_id else None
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
                        "customer_name": customer_map.get(h.customer_id),
                        "valid_from": _iso(h.valid_from),
                        "valid_to": _iso(h.valid_to),
                    }
                    for h in history
                ],
            }
        )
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
        "mode": job_connector_mode(session),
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


def operational_dashboard(
    session: Session,
    date_from: date | None = None,
    date_to: date | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Dashboard vận hành chỉ dùng TKQC đang gán cho khách hàng hoạt động."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    vn_tz = ZoneInfo("Asia/Ho_Chi_Minh")
    current_vn = current.astimezone(vn_tz)
    today = current_vn.date()
    start = date_from
    end = date_to or today

    assigned_pairs = session.execute(
        select(SyncedAdAccount, Customer)
        .join(Customer, SyncedAdAccount.customer_id == Customer.id)
        .where(Customer.is_active.is_(True))
        .order_by(SyncedAdAccount.act_id)
    ).all()
    synced_by_act = {
        account.act_id.replace("act_", "").strip(): (account, customer)
        for account, customer in assigned_pairs
    }

    def add_money(bucket: dict[str, Decimal], currency: str, value: Decimal) -> None:
        bucket[currency] = bucket.get(currency, Decimal("0")) + value

    threshold_by_currency: dict[str, Decimal] = {}
    for account, _customer in assigned_pairs:
        currency = (account.currency or "").upper()
        if not currency:
            continue
        balance = Decimal(str(account.balance or 0))
        add_money(threshold_by_currency, currency, balance)

    account_map = {account.id: account for account in session.scalars(select(AdAccount)).all()}
    campaigns_query = select(Campaign).where(
        Campaign.recognition_status == RECOGNITION_CONFIRMED,
        Campaign.report_period_end.isnot(None),
    )
    if start is not None:
        campaigns_query = campaigns_query.where(Campaign.report_period_end >= start)
    if end is not None:
        campaigns_query = campaigns_query.where(Campaign.report_period_end <= end)

    matched_campaigns: list[tuple[Campaign, SyncedAdAccount, Customer, str]] = []
    for campaign in session.scalars(campaigns_query.order_by(Campaign.report_period_end, Campaign.id)).all():
        ad_account = account_map.get(campaign.ad_account_id)
        if ad_account is None:
            continue
        clean_act = ad_account.meta_ad_account_id.replace("act_", "").strip()
        assigned = synced_by_act.get(clean_act)
        if assigned is None:
            continue
        synced, customer = assigned
        if campaign.customer_id != customer.id:
            continue
        matched_campaigns.append((campaign, synced, customer, clean_act))

    latest_snapshots: dict[int, SpendSnapshot] = {}
    if matched_campaigns:
        c_ids = [c.id for c, _, _, _ in matched_campaigns]
        snap_rn = func.row_number().over(
            partition_by=SpendSnapshot.campaign_id,
            order_by=(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc()),
        ).label("rn")
        snap_sub = select(SpendSnapshot.id.label("sid"), snap_rn).where(
            SpendSnapshot.campaign_id.in_(c_ids),
            SpendSnapshot.data_status == DATA_VERIFIED,
            SpendSnapshot.source == SOURCE_META_API,
        ).subquery()
        for snap in session.scalars(
            select(SpendSnapshot).join(snap_sub, SpendSnapshot.id == snap_sub.c.sid).where(snap_sub.c.rn == 1)
        ).all():
            latest_snapshots[snap.campaign_id] = snap

    chart: dict[str, dict[str, dict[str, Decimal]]] = {}
    today_spend: dict[str, Decimal] = {}
    today_fee: dict[str, Decimal] = {}
    top_accounts: dict[tuple[str, str], dict[str, Any]] = {}
    for campaign, synced, customer, clean_act in matched_campaigns:
        snapshot = latest_snapshots.get(campaign.id)
        if snapshot is None:
            continue
        currency = (snapshot.currency or synced.currency or "").upper()
        spend = Decimal(snapshot.spend_amount)
        fee = spend * Decimal(customer.fee_rate)
        business_date = campaign.report_period_end.isoformat()
        day = chart.setdefault(business_date, {"spend": {}, "fee": {}})
        add_money(day["spend"], currency, spend)
        add_money(day["fee"], currency, fee)
        if campaign.report_period_end == today:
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

    day_start_vn = datetime.combine(today, time.min, tzinfo=vn_tz)
    day_end_vn = datetime.combine(today, time.max, tzinfo=vn_tz)
    day_start_utc = day_start_vn.astimezone(timezone.utc)
    day_end_utc = day_end_vn.astimezone(timezone.utc)
    disabled_today = 0
    if assigned_pairs:
        assigned_act_ids = list({account.act_id for account, _ in assigned_pairs})
        prev_rn = func.row_number().over(
            partition_by=AdAccountSnapshot.act_id,
            order_by=(AdAccountSnapshot.snapshot_at.desc(), AdAccountSnapshot.id.desc()),
        ).label("rn")
        prev_sub = select(AdAccountSnapshot.id.label("sid"), prev_rn).where(
            AdAccountSnapshot.act_id.in_(assigned_act_ids),
            AdAccountSnapshot.snapshot_at < day_start_utc,
        ).subquery()
        prev_status_by_act = {
            s.act_id: (s.status_dot or "").upper()
            for s in session.scalars(
                select(AdAccountSnapshot).join(prev_sub, AdAccountSnapshot.id == prev_sub.c.sid).where(prev_sub.c.rn == 1)
            ).all()
        }
        today_snaps_by_act: dict[str, list[AdAccountSnapshot]] = {}
        for snap in session.scalars(
            select(AdAccountSnapshot).where(
                AdAccountSnapshot.act_id.in_(assigned_act_ids),
                AdAccountSnapshot.snapshot_at >= day_start_utc,
                AdAccountSnapshot.snapshot_at <= day_end_utc,
            ).order_by(AdAccountSnapshot.snapshot_at, AdAccountSnapshot.id)
        ).all():
            today_snaps_by_act.setdefault(snap.act_id, []).append(snap)

        for account, _customer in assigned_pairs:
            previous_status = prev_status_by_act.get(account.act_id)
            for snapshot in today_snaps_by_act.get(account.act_id, ()):
                status = (snapshot.status_dot or "").upper()
                if status == "DIE" and previous_status not in (None, "DIE"):
                    disabled_today += 1
                    break
                previous_status = status

    treasury = treasury_service.get_treasury_summary(session)
    commands = session.scalars(select(RemoteViaCommand).where(
        RemoteViaCommand.status.in_(("PENDING", "RUNNING", "PROCESSING", "COMPLETED")),
    ).order_by(RemoteViaCommand.created_at.desc(), RemoteViaCommand.id.desc()).limit(10)).all()
    meta_mode = job_connector_mode(session)

    return {
        "business_date": today.isoformat(),
        "meta_mode": meta_mode,
        "metrics": {
            "today_spend_by_currency": {key: str(value) for key, value in sorted(today_spend.items())},
            "debt_threshold_by_currency": {key: str(value) for key, value in sorted(threshold_by_currency.items())},
            "active_accounts": sum(1 for account, _ in assigned_pairs if account.status_dot == "LIVE"),
            "disabled_today": disabled_today,
            "fee_by_currency": {key: str(value) for key, value in sorted(today_fee.items())},
            "assigned_accounts": len(assigned_pairs),
            "warning_accounts": sum(1 for account, _ in assigned_pairs if account.status_dot == "WARNING"),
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
    }
