"""Customer ownership and dated Meta spend for shared accounts (D-093)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import re
import unicodedata

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from app.models.ad_account import AdAccount
from app.models.campaign import Campaign
from app.models.customer import Customer, utcnow
from app.models.shared_account import AccountCustomerLink, CampaignDailySpend, CampaignSpendBatch
from app.models.via import SyncedAdAccount


def customer_account_filter(customer_ids):
    ids = list(customer_ids)
    return or_(SyncedAdAccount.customer_id.in_(ids), exists().where(
        AccountCustomerLink.account_id == SyncedAdAccount.id,
        AccountCustomerLink.customer_id.in_(ids), AccountCustomerLink.active.is_(True)))


def accounts_for_customer(db: Session, customer_id: int) -> list[SyncedAdAccount]:
    return list(db.scalars(select(SyncedAdAccount).where(customer_account_filter([customer_id])).order_by(SyncedAdAccount.id)))


def split_customer_ids(db: Session, customer_ids):
    scope = set(customer_ids)
    accounts = db.scalars(select(SyncedAdAccount).where(customer_account_filter(scope), or_(
        exists().where(AccountCustomerLink.account_id == SyncedAdAccount.id, AccountCustomerLink.active.is_(True)),
        exists().where(CampaignSpendBatch.account_id == SyncedAdAccount.id))))
    return {cid for account in accounts for cid in member_ids(account) & scope}


def scoped_account_pairs(db: Session, allowed_customer_ids=None):
    query = select(Customer).where(Customer.is_active.is_(True))
    if allowed_customer_ids is not None:
        query = query.where(Customer.id.in_(allowed_customer_ids))
    customers = {c.id: c for c in db.scalars(query)}
    accounts = db.scalars(select(SyncedAdAccount).where(customer_account_filter(customers)))
    return [(account, customers[cid]) for account in accounts for cid in sorted(member_ids(account) & customers.keys())]


def member_ids(account: SyncedAdAccount) -> set[int]:
    return ({account.customer_id} if account.customer_id else set()) | {
        link.customer_id for link in account.customer_links if link.active}


def shared_ad_ids_for_customers(db, customer_ids):
    accounts = db.scalars(select(SyncedAdAccount).where(customer_account_filter(customer_ids)))
    return {ad.id for account in accounts if uses_campaign_spend(db, account)
            if (ad := _ad_account(db, account, create=False)) is not None}


def real_scoped_campaigns(db, customer_ids):
    shared_ids = shared_ad_ids_for_customers(db, customer_ids)
    return or_(Campaign.ad_account_id.notin_(shared_ids),
               ~Campaign.meta_campaign_id.startswith("daily_sync_") & ~Campaign.meta_campaign_id.startswith("monthly_sync_"))


def is_shared(account: SyncedAdAccount) -> bool:
    return len(member_ids(account)) > 1


def uses_campaign_spend(db: Session, account: SyncedAdAccount) -> bool:
    # Once split, never fall back to account totals when a co-customer is removed.
    return any(link.active for link in account.customer_links) or db.scalar(select(CampaignSpendBatch.id).where(
        CampaignSpendBatch.account_id == account.id).limit(1)) is not None


def set_members(db: Session, account: SyncedAdAccount, additional_ids: list[int]):
    ids = set(additional_ids) - {account.customer_id}
    if len(ids) > 50 or any(db.get(Customer, cid) is None for cid in ids):
        raise ValueError("Danh sách khách chạy chung không hợp lệ.")
    for link in account.customer_links:
        link.active = link.customer_id in ids
        ids.discard(link.customer_id)
    for cid in ids:
        account.customer_links.append(AccountCustomerLink(customer_id=cid, active=True))
    db.flush()
    reassign_campaigns(db, account)


def _normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).casefold().replace("đ", "d")
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).split())


def customer_aliases(db: Session, account: SyncedAdAccount):
    from app.services.teams import _parse_customer_name_from_tab
    from app.models.sheet_reports import SheetReportCustomerLink
    linked_titles = {}
    for link in db.scalars(select(SheetReportCustomerLink).where(
        SheetReportCustomerLink.customer_id.in_(member_ids(account)), SheetReportCustomerLink.active.is_(True))):
        linked_titles.setdefault(link.customer_id, []).append(link.source_title)
    result = {}
    for cid in member_ids(account):
        customer = db.get(Customer, cid)
        if customer is None:
            continue
        aliases = {customer.name}
        for title in (customer.sheet_tab_name, customer.internal_sheet_tab_name, *linked_titles.get(cid, [])):
            if title:
                aliases.add(_parse_customer_name_from_tab(title))
        result[cid] = {_normalize(alias or "") for alias in aliases}
    return result


def recognize_owner(db: Session, account: SyncedAdAccount, name: str, *, aliases=None) -> tuple[int | None, str]:
    matched = set()
    normalized = _normalize(name)
    for cid, tokens in (aliases if aliases is not None else customer_aliases(db, account)).items():
        for token in tokens:
            # Underscore is a delimiter too; Unicode letters/digits are not.
            if token and re.search(r"(?<![^\W_])" + re.escape(token) + r"(?![^\W_])", normalized):
                matched.add(cid)
    if len(matched) == 1:
        return matched.pop(), "AUTO"
    if matched:
        return None, "AMBIGUOUS"
    return account.customer_id, "PRIMARY" if account.customer_id else "UNRECOGNIZED"


def assign_campaign(db: Session, account: SyncedAdAccount, campaign: Campaign, *, aliases=None):
    if campaign.customer_assignment_source == "MANUAL" and campaign.customer_id in member_ids(account):
        return
    campaign.customer_id, campaign.customer_assignment_source = recognize_owner(db, account, campaign.name, aliases=aliases)
    campaign.recognition_status = "CONFIRMED" if campaign.customer_id else "UNRECOGNIZED"


def reassign_campaigns(db: Session, account: SyncedAdAccount):
    if not uses_campaign_spend(db, account):
        return
    ad = _ad_account(db, account, create=False)
    if ad:
        aliases = customer_aliases(db, account)
        for campaign in db.scalars(select(Campaign).where(Campaign.ad_account_id == ad.id)):
            if not campaign.meta_campaign_id.startswith(("daily_sync_", "monthly_sync_")):
                assign_campaign(db, account, campaign, aliases=aliases)


def refresh_shared_meta_cache(db: Session, customer: Customer, period: str, cached: dict):
    """GET /customers is DB-only; allocations may have changed since reconciliation."""
    from calendar import monthrange
    from zoneinfo import ZoneInfo
    from app.services.spend_reconciliation import _meta_spend_for_accounts
    from app.services.app_settings import get_fx_rates_for_month
    accounts = accounts_for_customer(db, customer.id)
    shared = [a for a in accounts if uses_campaign_spend(db, a)]
    if not shared:
        return cached
    year, month = map(int, period.split("-"))
    start = date(year, month, 1)
    end = min(date(year, month, monthrange(year, month)[1]), datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date())
    splits = [customer_campaign_spend(db, a, customer.id, start, end) for a in shared]
    complete = all(s.complete and not s.unassigned for s in splits)
    total, _, _, _, missing_fx = _meta_spend_for_accounts(db, accounts, period, get_fx_rates_for_month(db, period), customer_id=customer.id)
    value = str(total) if complete and not missing_fx else None
    error = next((s.error for s in splits if s.error), None)
    result = {**cached, "meta_spend": value, "meta_spend_vnd": value,
              "meta_error": None if value is not None else error or "Chưa đủ chi tiêu Campaign hoặc tỷ giá đã xác minh."}
    if value != cached.get("meta_spend_vnd"):
        result.update(discrepancy_status="NO_DATA", spend_discrepancy=None, net_discrepancy_vnd=None,
                      abs_discrepancy=None, abs_discrepancy_vnd=None,
                      discrepancy_summary="Chi tiêu phân bổ đã đổi; cần đối soát lại.")
    return result


def _ad_account(db: Session, account: SyncedAdAccount, *, create: bool):
    clean = account.act_id.removeprefix("act_")
    ad = db.scalar(select(AdAccount).where(AdAccount.meta_ad_account_id.in_([clean, f"act_{clean}"])))
    if ad is None and create:
        ad = AdAccount(meta_ad_account_id=clean, name=account.name, timezone_name=account.timezone_name or "Asia/Ho_Chi_Minh")
        db.add(ad)
        db.flush()
    return ad


def store_campaign_spend(db: Session, account: SyncedAdAccount, start: date, end: date,
                         payload: dict, *, fetched_at: datetime | None = None) -> CampaignSpendBatch:
    """Validate the ENTIRE response before appending a complete batch."""
    if start > end:
        raise ValueError("Khoảng ngày Meta không hợp lệ.")
    catalog = {str(c["id"]): c for c in payload["campaigns"]}
    parsed = []
    keys = set()
    for row in payload["insights"]:
        day = date.fromisoformat(str(row["date_start"]))
        cid = str(row["campaign_id"])
        amount = Decimal(str(row["spend"]))
        currency = str(row.get("account_currency") or "").upper()
        key = (cid, day)
        if (not start <= day <= end or row["date_stop"] != day.isoformat()
                or not amount.is_finite() or amount < 0 or not re.fullmatch("[A-Z]{3}", currency)
                or key in keys or not cid.isdigit()):
            raise ValueError("Chi tiêu Campaign thiếu/sai ngày, tiền tệ hoặc trùng dòng; giữ dữ liệu đã xác minh.")
        keys.add(key)
        catalog.setdefault(cid, {"id": cid, "name": row.get("campaign_name") or cid})
        parsed.append((cid, day, amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), currency))
    if any(not cid.isdigit() or not str(c.get("name") or "").strip() for cid, c in catalog.items()):
        raise ValueError("Campaign Meta không hợp lệ.")
    ad = _ad_account(db, account, create=True)
    campaigns = {}
    aliases = customer_aliases(db, account)
    for cid, item in catalog.items():
        campaign = db.scalar(select(Campaign).where(Campaign.meta_campaign_id == cid))
        if campaign is not None and campaign.ad_account_id != ad.id:
            raise ValueError("Campaign không thuộc TKQC đang đồng bộ.")
        if campaign is None:
            campaign = Campaign(meta_campaign_id=cid, ad_account_id=ad.id, name=item["name"])
            db.add(campaign)
        campaign.name = str(item["name"])[:500]
        campaign.meta_status = item.get("status") or campaign.meta_status or "UNKNOWN"
        assign_campaign(db, account, campaign, aliases=aliases)
        campaigns[cid] = campaign
    db.flush()
    batch = CampaignSpendBatch(account_id=account.id, date_start=start, date_end=end, fetched_at=fetched_at or utcnow())
    db.add(batch)
    db.flush()
    for cid, day, amount, currency in parsed:
        db.add(CampaignDailySpend(batch_id=batch.id, campaign_id=campaigns[cid].id,
                                 business_date=day, spend_amount=amount, currency=currency))
    db.flush()
    return batch


@dataclass
class CustomerCampaignSpend:
    by_currency: dict[str, Decimal] = field(default_factory=dict)
    by_day: dict[date, dict[str, Decimal]] = field(default_factory=dict)
    complete: bool = True
    unassigned: bool = False
    as_of: datetime | None = None
    error: str | None = None


def record_campaign_sync_error(db, account, start, end, exc):
    from app.connectors.meta import MetaAPIError
    db.add(CampaignSpendBatch(account_id=account.id, date_start=start, date_end=end,
                             data_status="API_ERROR", error=str(MetaAPIError(str(exc)))[:512]))
    db.flush()


def customer_campaign_spend(db: Session, account: SyncedAdAccount, customer_id: int,
                            start: date, end: date, *, campaign_ids: set[int] | None = None) -> CustomerCampaignSpend:
    """Latest COMPLETE response per day, owned campaigns only; never account totals."""
    if customer_id not in member_ids(account):
        raise PermissionError("Khách không được gắn trên TKQC.")
    result = CustomerCampaignSpend(complete=start <= end)
    batches = db.scalars(select(CampaignSpendBatch).where(
        CampaignSpendBatch.account_id == account.id,
        CampaignSpendBatch.date_start <= end, CampaignSpendBatch.date_end >= start,
    ).order_by(CampaignSpendBatch.fetched_at.desc(), CampaignSpendBatch.id.desc())).all()
    by_day = {}
    day = start
    while day <= end:
        latest = next((b for b in batches if b.date_start <= day <= b.date_end), None)
        if latest is not None and latest.data_status != "VERIFIED":
            result.complete = False
            result.error = latest.error
        batch = next((b for b in batches if b.date_start <= day <= b.date_end and b.data_status == "VERIFIED"), None)
        if batch is None:
            result.complete = False
        else:
            by_day[day] = batch.id
            result.by_day[day] = {}
            if result.as_of is None or batch.fetched_at < result.as_of:
                result.as_of = batch.fetched_at
        day += timedelta(days=1)
    if not by_day:
        return result
    rows = db.execute(select(CampaignDailySpend, Campaign.customer_id).join(Campaign).where(
        CampaignDailySpend.batch_id.in_(set(by_day.values())),
        CampaignDailySpend.business_date.between(start, end))).all()
    for row, owner in rows:
        if by_day.get(row.business_date) != row.batch_id:
            continue
        if owner is None and row.spend_amount:
            result.unassigned = True
        if owner != customer_id:
            continue
        if campaign_ids is not None and row.campaign_id not in campaign_ids:
            continue
        result.by_currency[row.currency] = result.by_currency.get(row.currency, Decimal("0")) + row.spend_amount
        daily = result.by_day[row.business_date]
        daily[row.currency] = daily.get(row.currency, Decimal("0")) + row.spend_amount
    return result


def scoped_month_spend(db: Session, account: SyncedAdAccount, customer_ids, *, end: date | None = None):
    """Allocated month summary for /tk and scoped AI views."""
    from zoneinfo import ZoneInfo
    end = end or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    totals = {}
    for cid in member_ids(account) & set(customer_ids):
        split = customer_campaign_spend(db, account, cid, end.replace(day=1), end)
        if not split.complete or split.unassigned:
            return None
        for cur, amount in split.by_currency.items():
            totals[cur] = totals.get(cur, Decimal("0")) + amount
    return totals


def campaign_spend_fields(db, campaign):
    from zoneinfo import ZoneInfo
    ad = db.get(AdAccount, campaign.ad_account_id)
    account = db.scalar(select(SyncedAdAccount).where(SyncedAdAccount.act_id == ad.meta_ad_account_id.removeprefix("act_"))) if ad else None
    if account is None or not uses_campaign_spend(db, account):
        return {}
    day = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    if campaign.customer_id not in member_ids(account):
        return {"spend": None, "latest_spend": None, "meta_error": "Campaign chưa được phân bổ."}
    split = customer_campaign_spend(db, account, campaign.customer_id, day.replace(day=1), day, campaign_ids={campaign.id})
    value = str(split.by_currency.get(account.currency, Decimal("0"))) if split.complete else None
    return {"spend": value, "latest_spend": value, "spend_by_currency": {c: str(v) for c, v in split.by_currency.items()},
            "spend_period": day.strftime("%Y-%m"), "meta_error": None if split.complete else "Chưa đủ dữ liệu Campaign theo ngày."}
