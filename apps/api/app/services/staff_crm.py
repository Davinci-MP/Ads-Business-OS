"""Dịch vụ CRM Quản lý Nhân viên: hồ sơ, phân công khách hàng, tính lương & hoa hồng bằng Decimal (ROUND_HALF_UP)."""

from __future__ import annotations

import calendar
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, or_, select, update
from sqlalchemy.orm import Session

from app.models.ad_account import AdAccount, AdAccountAssignment
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.models.spend import DATA_VERIFIED, SOURCE_META_API, SOURCE_META_API_DATED, SpendSnapshot
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser
from app.models.team import StaffTeamAssignment, Team
from app.models.telegram import TelegramBotConfig
from app.models.via import SyncedAdAccount
from app.services.sheet_report_store import latest_snapshot
from app.services.telegram_bot import parse_staff_customer_scope

ACQUISITION_STAFF_BROUGHT = "STAFF_BROUGHT"
ACQUISITION_COMPANY_ASSIGNED = "COMPANY_ASSIGNED"
BASIS_ON_SERVICE_FEE = "ON_SERVICE_FEE"
BASIS_ON_SPEND = "ON_SPEND"
STATUS_ACTIVE = "ACTIVE"
STATUS_INACTIVE = "INACTIVE"


def staff_access_profiles(session: Session) -> list[dict[str, Any]]:
    """Linking metadata, without payroll calculations or credentials."""
    customers: dict[int, list[int]] = {}
    teams: dict[int, list[int]] = {}
    for row in session.scalars(select(StaffCustomerAssignment).where(StaffCustomerAssignment.is_active.is_(True))):
        customers.setdefault(row.staff_id, []).append(row.customer_id)
    for row in session.scalars(select(StaffTeamAssignment).where(
        StaffTeamAssignment.is_active.is_(True), StaffTeamAssignment.manage_full_team.is_(True),
    )):
        teams.setdefault(row.staff_id, []).append(row.team_id)
    return [{"id": member.id, "name": member.name, "user_id": member.user_id, "status": member.status,
             "assigned_customer_ids": sorted(customers.get(member.id, [])), "team_ids": sorted(teams.get(member.id, []))}
            for member in session.scalars(select(StaffMember).order_by(StaffMember.name, StaffMember.id))]


def lock_login_account(session: Session, user_id: int) -> None:
    # Flush pending session revocations before the SQLite-compatible locking write.
    session.flush()
    session.execute(update(StaffUser).where(StaffUser.id == user_id).values(token_version=StaffUser.token_version))


def bind_login_account(session: Session, member: StaffMember, user: StaffUser) -> None:
    if member.user_id is not None and member.user_id != user.id:
        raise ValueError("Nhân viên CRM đã có tài khoản đăng nhập. Hãy mở Phân quyền tài khoản hiện có.")
    lock_login_account(session, user.id)
    other = session.scalar(select(StaffMember.id).where(StaffMember.user_id == user.id, StaffMember.id != member.id))
    if other is not None:
        raise ValueError("Tài khoản đăng nhập đã liên kết với nhân viên CRM khác.")
    claimed = session.execute(update(StaffMember).where(
        StaffMember.id == member.id, or_(StaffMember.user_id.is_(None), StaffMember.user_id == user.id),
    ).values(user_id=user.id))
    if claimed.rowcount != 1:
        raise ValueError("Nhân viên CRM đã có tài khoản đăng nhập. Hãy mở Phân quyền tài khoản hiện có.")
    session.refresh(member)


def sync_crm_access_from_login(session: Session, user: StaffUser, *, customer_ids: list[int] | None = None,
                               team_ids: list[int] | None = None, full_name: str | None = None) -> None:
    lock_login_account(session, user.id)
    members = session.scalars(select(StaffMember).where(StaffMember.user_id == user.id)).all()
    if len(members) > 1:
        raise ValueError("Tài khoản đang liên kết nhiều hồ sơ CRM; cần gỡ liên kết trùng trước khi sửa quyền.")
    if not members:
        return
    member = members[0]
    if full_name is not None:
        member.name = full_name.strip()
    if customer_ids is not None:
        existing = {a.customer_id: a for a in session.scalars(select(StaffCustomerAssignment).where(StaffCustomerAssignment.staff_id == member.id))}
        selected = set(customer_ids)
        for cid, assignment in existing.items():
            assignment.is_active = cid in selected
        for cid in selected - existing.keys():
            session.add(StaffCustomerAssignment(staff_id=member.id, customer_id=cid))
    if team_ids is not None:
        existing_teams = {a.team_id: a for a in session.scalars(select(StaffTeamAssignment).where(StaffTeamAssignment.staff_id == member.id))}
        selected_teams = set(team_ids)
        for tid, assignment in existing_teams.items():
            if assignment.manage_full_team:
                assignment.is_active = tid in selected_teams
            if tid in selected_teams:
                assignment.is_active = assignment.manage_full_team = True
        for tid in selected_teams - existing_teams.keys():
            session.add(StaffTeamAssignment(staff_id=member.id, team_id=tid, manage_full_team=True))
    session.flush()


def adopt_login_access(session: Session, member: StaffMember, user: StaffUser) -> None:
    """Khi vừa liên kết: hồ sơ CRM chưa có phạm vi thì nhận phạm vi đang có của tài khoản login.

    Hồ sơ đã có phạm vi thì CRM là nguồn quyền duy nhất. Gọi sau bind_login_account.
    """
    has_grant = session.scalar(select(StaffCustomerAssignment.id).where(
        StaffCustomerAssignment.staff_id == member.id, StaffCustomerAssignment.is_active.is_(True),
    ).limit(1)) or session.scalar(select(StaffTeamAssignment.id).where(
        StaffTeamAssignment.staff_id == member.id, StaffTeamAssignment.is_active.is_(True),
        StaffTeamAssignment.manage_full_team.is_(True),
    ).limit(1))
    if has_grant:
        return
    customer_ids = sorted({int(cid) for cid in (user.assigned_customer_ids or [])})
    team_ids = sorted({int(tid) for tid in (user.team_ids or [])})
    for model, ids, label in ((Customer, customer_ids, "khách hàng"), (Team, team_ids, "Team")):
        missing = sorted(set(ids) - set(session.scalars(select(model.id).where(model.id.in_(ids)))))
        if missing:
            raise ValueError(
                f"Tài khoản đang giữ {label} không còn tồn tại: {', '.join(map(str, missing))}. "
                "Sửa phân quyền tài khoản trước khi liên kết."
            )
    sync_crm_access_from_login(session, user, customer_ids=customer_ids, team_ids=team_ids)


def sync_linked_login_access(session: Session) -> None:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for profile in staff_access_profiles(session):
        if profile["user_id"] is not None:
            grouped.setdefault(profile["user_id"], []).append(profile)
    if not grouped:
        return
    for user in session.scalars(select(StaffUser).where(StaffUser.id.in_(grouped))):
        profiles = grouped[user.id]
        active = [p for p in profiles if p["status"] == STATUS_ACTIVE]
        user.assigned_customer_ids = sorted({cid for p in active for cid in p["assigned_customer_ids"]})
        user.team_ids = sorted({tid for p in active for tid in p["team_ids"]})
        if len(profiles) == 1:
            user.full_name = profiles[0]["name"]


def _round_money(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def default_month_vn() -> str:
    return datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")


def _month_bounds(month: str) -> tuple[date, date]:
    parts = month.strip().split("-")
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        raise ValueError("Tháng phải theo định dạng YYYY-MM")
    year, month_num = int(parts[0]), int(parts[1])
    if not (1 <= month_num <= 12):
        raise ValueError("Tháng phải từ 01 đến 12")
    last_day = calendar.monthrange(year, month_num)[1]
    return date(year, month_num, 1), date(year, month_num, last_day)


def sync_staff_telegram_scope(session: Session) -> None:
    """Đồng bộ phạm vi khách hàng từ CRM Nhân viên sang TelegramBotConfig.staff_customer_scope."""
    sync_linked_login_access(session)
    cfg = session.execute(
        select(TelegramBotConfig)
        .where(TelegramBotConfig.is_active.is_(True))
        .order_by(desc(TelegramBotConfig.id))
        .limit(1)
    ).scalar_one_or_none()
    if cfg is None:
        return

    scope = parse_staff_customer_scope(cfg.staff_customer_scope)
    admin_cid = (cfg.admin_chat_id or "").strip()
    if admin_cid:
        scope.pop(admin_cid, None)
    allowed_list = [c.strip() for c in (cfg.allowed_chat_ids or "").split(",") if c.strip()]

    members = session.scalars(select(StaffMember).order_by(StaffMember.id)).all()
    active_assignments = session.scalars(
        select(StaffCustomerAssignment).where(StaffCustomerAssignment.is_active.is_(True))
    ).all()
    team_assignments = session.scalars(
        select(StaffTeamAssignment).where(
            StaffTeamAssignment.is_active.is_(True),
            StaffTeamAssignment.manage_full_team.is_(True),
        )
    ).all()
    team_ids = sorted({ta.team_id for ta in team_assignments})
    custs_by_team: dict[int, list[int]] = {}
    if team_ids:
        for cid, tid in session.execute(
            select(Customer.id, Customer.team_id).where(
                Customer.team_id.in_(team_ids),
                Customer.is_active.is_(True),
            )
        ).all():
            if tid is not None:
                custs_by_team.setdefault(tid, []).append(cid)

    cids_by_staff: dict[int, list[int]] = {}
    for asg in active_assignments:
        cids_by_staff.setdefault(asg.staff_id, []).append(asg.customer_id)
    for ta in team_assignments:
        cids_by_staff.setdefault(ta.staff_id, []).extend(custs_by_team.get(ta.team_id, []))

    for member in members:
        chat_id = (member.telegram_chat_id or "").strip()
        if not chat_id:
            continue
        if admin_cid and chat_id == admin_cid:
            # Không bao giờ hạ quyền hoặc ghi đè admin_chat_id vào phạm vi nhân viên bị giới hạn
            if chat_id not in allowed_list:
                allowed_list.append(chat_id)
            continue
        if member.status == STATUS_ACTIVE:
            cust_ids = sorted(set(cids_by_staff.get(member.id, [])))
            scope[chat_id] = {"name": member.name, "customer_ids": cust_ids}
            if chat_id not in allowed_list:
                allowed_list.append(chat_id)
        else:
            scope.pop(chat_id, None)

    cfg.staff_customer_scope = json.dumps(scope, ensure_ascii=False)
    cfg.allowed_chat_ids = ", ".join(allowed_list)


def _to_dec_or_none(raw: Any) -> Optional[Decimal]:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        dec = Decimal(str(raw).strip())
        return dec if dec.is_finite() else None
    except InvalidOperation:
        return None


def _customer_month_metrics(
    session: Session,
    customer_ids: list[int],
    month_start: date,
    month_end: date,
) -> dict[int, dict[str, Any]]:
    """Tổng hợp chi tiêu & phí dịch vụ theo thứ tự ưu tiên:
    1. Số đối soát trên Google Sheet kỳ YYYY-MM (SheetReportSnapshot).
    2. SpendSnapshot trong tháng (theo Campaign / AdAccountAssignment) hoặc SyncedAdAccount.amount_spent.
    """
    if not customer_ids:
        return {}

    customers = {
        c.id: c
        for c in session.scalars(select(Customer).where(Customer.id.in_(customer_ids))).all()
    }
    period_key = month_start.strftime("%Y-%m")

    # Ưu tiên 1: Số liệu đối soát từ Google Sheet kỳ YYYY-MM
    sheet_spend_by_cust: dict[int, Decimal] = {}
    sheet_fee_by_cust: dict[int, Decimal] = {}
    source = session.scalar(
        select(SheetReportSource).where(
            SheetReportSource.period == period_key,
            SheetReportSource.active.is_(True),
        )
    )
    if source is not None:
        snapshot = latest_snapshot(session, source.id)
        if snapshot and snapshot.report:
            links = {
                l.customer_id: l
                for l in session.scalars(
                    select(SheetReportCustomerLink).where(
                        SheetReportCustomerLink.source_id == source.id,
                        SheetReportCustomerLink.customer_id.in_(customer_ids),
                        SheetReportCustomerLink.active.is_(True),
                    )
                ).all()
            }
            tabs_by_sheet_id = {
                t.get("sheet_id"): t for t in (snapshot.report.get("customers") or [])
            }
            for cid, link in links.items():
                tab = tabs_by_sheet_id.get(link.sheet_id)
                if not tab:
                    continue
                totals = tab.get("tab_source_totals") or {}
                s_val = _to_dec_or_none((totals.get("spend_vnd") or {}).get("value"))
                if s_val is not None:
                    sheet_spend_by_cust[cid] = _round_money(s_val)
                f_val = _to_dec_or_none((totals.get("fee") or {}).get("value"))
                if f_val is not None:
                    sheet_fee_by_cust[cid] = _round_money(f_val)

    # Ưu tiên 2a: Tổng hợp SpendSnapshot trong tháng (Campaign.customer_id hoặc AdAccountAssignment)
    assigned_ad_account_to_cust: dict[int, int] = {}
    for asg in session.scalars(
        select(AdAccountAssignment).where(
            AdAccountAssignment.customer_id.in_(customer_ids),
            AdAccountAssignment.valid_to.is_(None),
        )
    ).all():
        assigned_ad_account_to_cust[asg.ad_account_id] = asg.customer_id

    camp_filters = [Campaign.customer_id.in_(customer_ids)]
    if assigned_ad_account_to_cust:
        camp_filters.append(Campaign.ad_account_id.in_(list(assigned_ad_account_to_cust.keys())))

    from app.services.customer_campaign_spend import scoped_account_pairs, uses_campaign_spend, customer_campaign_spend, _ad_account
    pairs = scoped_account_pairs(session, set(customer_ids))
    shared_accounts = {acc.id: acc for acc, _ in pairs if uses_campaign_spend(session, acc)}
    shared_ad_ids = {ad.id for acc in shared_accounts.values() if (ad := _ad_account(session, acc, create=False))}
    campaigns = session.scalars(
        select(Campaign).where(
            or_(*camp_filters),
            Campaign.ad_account_id.notin_(shared_ad_ids),
            Campaign.recognition_status == RECOGNITION_CONFIRMED,
            Campaign.report_period_end >= month_start,
            Campaign.report_period_end <= month_end,
        )
    ).all()

    latest_snap_by_camp: dict[int, SpendSnapshot] = {}
    if campaigns:
        c_ids = [c.id for c in campaigns]
        rn = func.row_number().over(
            partition_by=SpendSnapshot.campaign_id,
            order_by=(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc()),
        ).label("rn")
        sub = select(SpendSnapshot.id.label("sid"), rn).where(
            SpendSnapshot.campaign_id.in_(c_ids),
            SpendSnapshot.data_status == DATA_VERIFIED,
            SpendSnapshot.source.in_([SOURCE_META_API, SOURCE_META_API_DATED]),
        ).subquery()
        for snap in session.scalars(
            select(SpendSnapshot).join(sub, SpendSnapshot.id == sub.c.sid).where(sub.c.rn == 1)
        ).all():
            latest_snap_by_camp[snap.campaign_id] = snap

    snap_spend_by_cust: dict[int, Decimal] = {cid: Decimal("0.00") for cid in customer_ids}
    for camp in campaigns:
        snap = latest_snap_by_camp.get(camp.id)
        if snap is None:
            continue
        owner_cid = camp.customer_id if camp.customer_id in customers else assigned_ad_account_to_cust.get(camp.ad_account_id)
        if owner_cid is None:
            continue
        snap_spend_by_cust[owner_cid] = snap_spend_by_cust.get(owner_cid, Decimal("0.00")) + Decimal(
            str(snap.spend_amount)
        )

    # Ưu tiên 2b & đếm TKQC LIVE/DIE: SyncedAdAccount.amount_spent / total_spend
    acc_counts: dict[int, dict[str, int]] = {
        cid: {"live": 0, "die": 0, "total": 0} for cid in customer_ids
    }
    synced_spend_by_cust: dict[int, Decimal] = {cid: Decimal("0.00") for cid in customer_ids}
    from app.services.app_settings import get_fx_rates_for_month
    from app.services.spend_reconciliation import _convert_to_vnd
    split_errors = {}
    for acc, owner in pairs:
        bucket = acc_counts[owner.id]
        bucket["total"] += 1
        dot = (acc.status_dot or "").upper()
        if dot == "LIVE":
            bucket["live"] += 1
        elif dot == "DIE":
            bucket["die"] += 1
        if acc.id in shared_accounts:
            split = customer_campaign_spend(session, acc, owner.id, month_start, min(month_end, datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()))
            if not split.complete or split.unassigned:
                split_errors[owner.id] = "Chưa đủ chi tiêu Campaign đã phân bổ."
            rates = get_fx_rates_for_month(session, month_start.strftime("%Y-%m"))
            for currency, amount in split.by_currency.items():
                value, missing = _convert_to_vnd(amount, currency, rates)
                if missing:
                    split_errors[owner.id] = f"Thiếu tỷ giá {currency}."
                snap_spend_by_cust[owner.id] += value
            continue
        raw_spent = acc.amount_spent if acc.amount_spent is not None else acc.total_spend
        dec_spent = _to_dec_or_none(raw_spent)
        if dec_spent is not None:
            synced_spend_by_cust[owner.id] += dec_spent

    out: dict[int, dict[str, Any]] = {}
    for cid in customer_ids:
        cust = customers.get(cid)
        fee_rate = Decimal(str(cust.fee_rate)) if (cust and cust.fee_rate is not None) else Decimal("0.0400")
        if any(owner.id == cid and acc.id in shared_accounts for acc, owner in pairs):
            from app.services.app_settings import get_customer_fee_for_month
            fee_rate = get_customer_fee_for_month(session, cid, period_key, fee_rate)

        if cid in sheet_spend_by_cust:
            spend = sheet_spend_by_cust[cid]
            service_fee = sheet_fee_by_cust.get(cid) or _round_money(spend * fee_rate)
        else:
            snap_spend = _round_money(snap_spend_by_cust.get(cid, Decimal("0.00")))
            spend = snap_spend if snap_spend > Decimal("0.00") else _round_money(synced_spend_by_cust.get(cid, Decimal("0.00")))
            service_fee = _round_money(spend * fee_rate)

        out[cid] = {
            "meta_error": split_errors.get(cid),
            "customer": cust,
            "spend": spend,
            "service_fee": service_fee,
            "accounts": acc_counts[cid],
        }
    return out


def compute_assignment_commission(
    assignment: StaffCustomerAssignment,
    spend: Decimal,
    service_fee: Decimal,
) -> Decimal:
    rate = Decimal(str(assignment.commission_rate))
    if assignment.commission_basis == BASIS_ON_SPEND:
        return _round_money(spend * rate)
    return _round_money(service_fee * rate)


def _is_new_brought_in_month(
    assignment: StaffCustomerAssignment,
    month_start: date,
    month_end: date,
) -> bool:
    if assignment.acquisition_type != ACQUISITION_STAFF_BROUGHT:
        return False
    ref_date = assignment.effective_from or (
        assignment.created_at.date() if assignment.created_at else None
    )
    return ref_date is not None and month_start <= ref_date <= month_end


def list_staff_overview(session: Session, month: Optional[str] = None) -> dict[str, Any]:
    target_month = (month or default_month_vn()).strip()
    month_start, month_end = _month_bounds(target_month)

    members = session.scalars(select(StaffMember).order_by(StaffMember.id.desc())).all()
    active_assignments = session.scalars(
        select(StaffCustomerAssignment).where(StaffCustomerAssignment.is_active.is_(True))
    ).all()
    full_team_assignments = session.scalars(
        select(StaffTeamAssignment).where(
            StaffTeamAssignment.is_active.is_(True),
            StaffTeamAssignment.manage_full_team.is_(True),
        )
    ).all()
    active_customers_by_team: dict[int, list[Customer]] = {}
    full_team_ids = sorted({ta.team_id for ta in full_team_assignments})
    if full_team_ids:
        for c in session.scalars(
            select(Customer).where(Customer.team_id.in_(full_team_ids), Customer.is_active.is_(True))
        ).all():
            if c.team_id is not None:
                active_customers_by_team.setdefault(c.team_id, []).append(c)

    direct_cids_by_staff: dict[int, set[int]] = {}
    asg_by_staff: dict[int, list[StaffCustomerAssignment]] = {}
    for asg in active_assignments:
        asg_by_staff.setdefault(asg.staff_id, []).append(asg)
        direct_cids_by_staff.setdefault(asg.staff_id, set()).add(asg.customer_id)

    team_asg_by_staff: dict[int, list[StaffTeamAssignment]] = {}
    all_cust_ids_set: set[int] = {a.customer_id for a in active_assignments}
    for ta in full_team_assignments:
        team_asg_by_staff.setdefault(ta.staff_id, []).append(ta)
        for c in active_customers_by_team.get(ta.team_id, []):
            all_cust_ids_set.add(c.id)

    all_cust_ids = sorted(all_cust_ids_set)
    cust_metrics = _customer_month_metrics(session, all_cust_ids, month_start, month_end)

    team_names_by_id = {t.id: t.name for t in session.scalars(select(Team)).all()}
    items: list[dict[str, Any]] = []
    total_payroll = Decimal("0.00")
    total_new_brought = 0
    managed_customer_ids: set[int] = set()

    for m in members:
        asgs = asg_by_staff.get(m.id, [])
        direct_cids = direct_cids_by_staff.get(m.id, set())
        team_asgs = team_asg_by_staff.get(m.id, [])
        base_salary = _round_money(Decimal(str(m.base_salary or 0)))
        total_commission = Decimal("0.00")
        total_spend = Decimal("0.00")
        new_brought = 0
        staff_cust_seen: set[int] = set()

        for asg in asgs:
            staff_cust_seen.add(asg.customer_id)
            managed_customer_ids.add(asg.customer_id)
            cm = cust_metrics.get(asg.customer_id, {})
            spend = cm.get("spend", Decimal("0.00"))
            service_fee = cm.get("service_fee", Decimal("0.00"))
            total_spend += spend
            total_commission += compute_assignment_commission(asg, spend, service_fee)
            if _is_new_brought_in_month(asg, month_start, month_end):
                new_brought += 1

        for ta in team_asgs:
            t_rate = Decimal(str(ta.commission_rate))
            for c in active_customers_by_team.get(ta.team_id, []):
                if c.id in direct_cids or c.id in staff_cust_seen:
                    continue  # Cấu hình riêng từng khách ghi đè mức mặc định của Team
                staff_cust_seen.add(c.id)
                managed_customer_ids.add(c.id)
                cm = cust_metrics.get(c.id, {})
                spend = cm.get("spend", Decimal("0.00"))
                service_fee = cm.get("service_fee", Decimal("0.00"))
                total_spend += spend
                if ta.commission_basis == BASIS_ON_SPEND:
                    total_commission += _round_money(spend * t_rate)
                else:
                    total_commission += _round_money(service_fee * t_rate)

        total_commission = _round_money(total_commission)
        total_income = _round_money(base_salary + total_commission)
        if m.status == STATUS_ACTIVE:
            total_payroll += total_income
        total_new_brought += new_brought

        items.append({
            "data_status": "UNVERIFIED" if any(cust_metrics.get(cid, {}).get("meta_error") for cid in staff_cust_seen) else "VERIFIED",
            "id": m.id,
            "name": m.name,
            "phone": m.phone,
            "telegram_chat_id": m.telegram_chat_id,
            "telegram_username": m.telegram_username,
            "role_title": m.role_title,
            "joined_at": m.joined_at.isoformat() if m.joined_at else None,
            "base_salary": str(base_salary),
            "status": m.status,
            "note": m.note,
            "user_id": m.user_id,
            "customers_count": len(staff_cust_seen),
            "full_team_names": [team_names_by_id[ta.team_id] for ta in team_asgs if ta.team_id in team_names_by_id],
            "new_brought_count": new_brought,
            "customers_spend": str(_round_money(total_spend)),
            "commission_amount": str(total_commission),
            "total_income": str(total_income),
        })

    return {
        "month": target_month,
        "summary": {
            "active_staff_count": sum(1 for m in members if m.status == STATUS_ACTIVE),
            "managed_customers_count": len(managed_customer_ids),
            "new_brought_customers_count": total_new_brought,
            "total_payroll_estimated": str(_round_money(total_payroll)),
        },
        "items": items,
    }


def get_staff_detail(session: Session, staff_id: int, month: Optional[str] = None) -> dict[str, Any]:
    member = session.get(StaffMember, staff_id)
    if member is None:
        raise LookupError("Không tìm thấy nhân viên")

    target_month = (month or default_month_vn()).strip()
    month_start, month_end = _month_bounds(target_month)

    assignments = session.scalars(
        select(StaffCustomerAssignment)
        .where(
            StaffCustomerAssignment.staff_id == member.id,
            StaffCustomerAssignment.is_active.is_(True),
        )
        .order_by(StaffCustomerAssignment.id)
    ).all()
    team_assignments = session.scalars(
        select(StaffTeamAssignment)
        .where(
            StaffTeamAssignment.staff_id == member.id,
            StaffTeamAssignment.is_active.is_(True),
        )
        .order_by(StaffTeamAssignment.id)
    ).all()
    teams_map = {t.id: t for t in session.scalars(select(Team)).all()}
    full_team_ids = [ta.team_id for ta in team_assignments if ta.manage_full_team]
    team_customers: list[Customer] = (
        session.scalars(
            select(Customer)
            .where(Customer.team_id.in_(full_team_ids), Customer.is_active.is_(True))
            .order_by(Customer.id)
        ).all()
        if full_team_ids
        else []
    )
    direct_cid_set = {a.customer_id for a in assignments}
    cust_ids = sorted(direct_cid_set | {c.id for c in team_customers})
    cust_metrics = _customer_month_metrics(session, cust_ids, month_start, month_end)

    customer_rows: list[dict[str, Any]] = []
    total_commission = Decimal("0.00")
    total_spend = Decimal("0.00")
    new_brought = 0

    for asg in assignments:
        cm = cust_metrics.get(asg.customer_id, {})
        cust = cm.get("customer")
        if cust is None:
            continue
        spend = cm.get("spend", Decimal("0.00"))
        service_fee = cm.get("service_fee", Decimal("0.00"))
        commission = compute_assignment_commission(asg, spend, service_fee)
        total_spend += spend
        total_commission += commission
        is_new = _is_new_brought_in_month(asg, month_start, month_end)
        if is_new:
            new_brought += 1

        acc = cm.get("accounts", {"live": 0, "die": 0, "total": 0})
        t_obj = teams_map.get(cust.team_id) if cust.team_id else None
        customer_rows.append({
            "assignment_id": asg.id,
            "source": "DIRECT",
            "meta_error": cm.get("meta_error"),
            "team_id": cust.team_id,
            "team_name": t_obj.name if t_obj else None,
            "company_name": t_obj.company_name if t_obj else None,
            "customer_id": cust.id,
            "customer_name": cust.name,
            "customer_fee_rate": str(cust.fee_rate),
            "acquisition_type": asg.acquisition_type,
            "commission_basis": asg.commission_basis,
            "commission_rate": str(asg.commission_rate),
            "effective_from": asg.effective_from.isoformat() if asg.effective_from else None,
            "is_new_this_month": is_new,
            "note": asg.note,
            "spend": str(spend),
            "service_fee": str(service_fee),
            "commission_amount": str(commission),
            "live_accounts": acc["live"],
            "die_accounts": acc["die"],
            "total_accounts": acc["total"],
        })

    seen_team_cids = set(direct_cid_set)
    ta_by_team = {ta.team_id: ta for ta in team_assignments if ta.manage_full_team}
    for cust in team_customers:
        if cust.id in seen_team_cids or cust.team_id not in ta_by_team:
            continue
        seen_team_cids.add(cust.id)
        ta = ta_by_team[cust.team_id]
        cm = cust_metrics.get(cust.id, {})
        spend = cm.get("spend", Decimal("0.00"))
        service_fee = cm.get("service_fee", Decimal("0.00"))
        t_rate = Decimal(str(ta.commission_rate))
        commission = _round_money(spend * t_rate) if ta.commission_basis == BASIS_ON_SPEND else _round_money(service_fee * t_rate)
        total_spend += spend
        total_commission += commission
        acc = cm.get("accounts", {"live": 0, "die": 0, "total": 0})
        t_obj = teams_map.get(cust.team_id)
        customer_rows.append({
            "assignment_id": None,
            "source": "TEAM",
            "meta_error": cm.get("meta_error"),
            "team_id": cust.team_id,
            "team_name": t_obj.name if t_obj else None,
            "company_name": t_obj.company_name if t_obj else None,
            "customer_id": cust.id,
            "customer_name": cust.name,
            "customer_fee_rate": str(cust.fee_rate),
            "acquisition_type": ACQUISITION_COMPANY_ASSIGNED,
            "commission_basis": ta.commission_basis,
            "commission_rate": str(ta.commission_rate),
            "effective_from": None,
            "is_new_this_month": False,
            "note": f"Quản lý toàn bộ Team {t_obj.name}" if t_obj else "Quản lý toàn bộ Team",
            "spend": str(spend),
            "service_fee": str(service_fee),
            "commission_amount": str(commission),
            "live_accounts": acc["live"],
            "die_accounts": acc["die"],
            "total_accounts": acc["total"],
        })

    base_salary = _round_money(Decimal(str(member.base_salary or 0)))
    total_commission = _round_money(total_commission)
    total_income = _round_money(base_salary + total_commission)

    return {
        "month": target_month,
        "staff": {
            "id": member.id,
            "name": member.name,
            "phone": member.phone,
            "telegram_chat_id": member.telegram_chat_id,
            "telegram_username": member.telegram_username,
            "role_title": member.role_title,
            "joined_at": member.joined_at.isoformat() if member.joined_at else None,
            "base_salary": str(base_salary),
            "status": member.status,
            "note": member.note,
            "user_id": member.user_id,
        },
        "income": {
            "base_salary": str(base_salary),
            "total_commission": str(total_commission),
            "total_income": str(total_income),
            "customers_spend": str(_round_money(total_spend)),
            "customers_count": len(customer_rows),
            "new_brought_count": new_brought,
        },
        "customers": customer_rows,
        # Team suy ra từ khách đang phụ trách. Chỉ để hiển thị: KHÔNG cấp quyền trên cả Team.
        "customer_teams": [
            {"team_id": tid, "team_name": teams_map[tid].name, "company_name": teams_map[tid].company_name}
            for tid in sorted({row["team_id"] for row in customer_rows if row["team_id"] in teams_map})
        ],
        "team_assignments": [
            {
                "id": ta.id,
                "team_id": ta.team_id,
                "team_name": teams_map[ta.team_id].name if ta.team_id in teams_map else f"Team #{ta.team_id}",
                "manage_full_team": bool(ta.manage_full_team),
                "commission_basis": ta.commission_basis,
                "commission_rate": str(ta.commission_rate),
            }
            for ta in team_assignments
        ],
    }
