"""Customer finance tiles: source Sheet balances, dated spend, no external mutations."""
from __future__ import annotations

import calendar
import contextvars
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import parse_spreadsheet_url, sheets_read_batch
from app.models import AdAccount, Campaign, Customer, SpendSnapshot, SyncedAdAccount
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.services import customer_sheets
from app.services.app_settings import get_fx_rates_for_month
from app.services.sheet_report_store import latest_snapshot
from app.models.spend import SOURCE_META_API, SOURCE_META_API_DATED
from app.services.spend_reconciliation import VN_TZ, _convert_to_vnd, _to_decimal
from app.services.topup_reconciliation import SHEET_DEADLINE_SECONDS, SHEET_WORKERS, _configured_currencies

logger = logging.getLogger(__name__)


def _money(value: Decimal, currency: str) -> str:
    unit = Decimal("1") if currency == "VND" else Decimal("0.01")
    return format(value.quantize(unit, rounding=ROUND_HALF_UP), "f")


def _field(tab: dict, field: str) -> dict[str, Decimal] | None:
    raw = (tab.get("tab_source_totals") or {}).get(field) or {}
    if not isinstance(raw, dict):
        return None
    value = _to_decimal(raw.get("value"))
    if value is None:
        return None
    return {str(raw.get("currency") or "VND").upper(): value}


def _valid_tab(tab: Any, period: str) -> bool:
    if not isinstance(tab, dict) or tab.get("profile_status") in {"SOURCE_ERROR", "STRUCTURE_ERROR"}:
        return False
    periods = tab.get("source_periods") or []
    return (not periods or period in periods) and tab.get("source_config_period") in (None, period)


# Dashboard được F5 liên tục: kết quả đọc Sheet trực tiếp được giữ ngắn hạn trong bộ nhớ tiến trình để mỗi lần
# tải trang KHÔNG bắn lại hàng chục request Google Sheets. Tab đọc thành công giữ 5 phút; lỗi/không hợp lệ giữ
# 2 phút (đủ để F5 không làm quá tải quota, vẫn tự thử lại sớm). Chỉ là cache cục bộ từng tiến trình.
DIRECT_CACHE_TTL_SECONDS = 300.0
DIRECT_MISS_TTL_SECONDS = 120.0
_DIRECT_CACHE: dict[tuple, tuple[float, dict | None]] = {}
_DIRECT_CACHE_MAX_ENTRIES = 512
_DIRECT_LOCK = threading.Lock()


def clear_direct_read_cache() -> None:
    with _DIRECT_LOCK:
        _DIRECT_CACHE.clear()


def _direct_key(target: SimpleNamespace, period: str) -> tuple:
    # Đổi link/tab/tên khách là đổi key → không dùng nhầm dữ liệu cũ.
    return (target.id, period, (target.public_sheet_url or "").strip(), (target.sheet_url or "").strip(),
            (target.sheet_tab_name or "").strip(), target.name)


def _cached_direct(key: tuple) -> tuple[bool, dict | None]:
    with _DIRECT_LOCK:
        entry = _DIRECT_CACHE.get(key)
        if entry is not None and entry[0] > time.monotonic():
            return True, entry[1]
        return False, None


def _store_direct(key: tuple, tab: dict | None) -> None:
    now = time.monotonic()
    ttl = DIRECT_CACHE_TTL_SECONDS if tab is not None else DIRECT_MISS_TTL_SECONDS
    with _DIRECT_LOCK:
        if len(_DIRECT_CACHE) >= _DIRECT_CACHE_MAX_ENTRIES:
            for stale in [k for k, (expires, _) in _DIRECT_CACHE.items() if expires <= now]:
                del _DIRECT_CACHE[stale]
            if len(_DIRECT_CACHE) >= _DIRECT_CACHE_MAX_ENTRIES:
                _DIRECT_CACHE.clear()
        _DIRECT_CACHE[key] = (now + ttl, tab)


def _read_direct(target: SimpleNamespace, period: str) -> dict | None:
    try:
        result = customer_sheets.read_customer_direct_sheet_tab(target, period=period)
        tab = result.get("tab")
        # Reader cũ có thể trả lại gid tháng khác khi không tìm được tab tháng yêu cầu.
        from app.services.teams import _extract_month_match
        match = _extract_month_match(str(result.get("tab_title") or ""), target.name)
        if match and match[1] != int(period[5:]):
            return None
        return tab if _valid_tab(tab, period) else None
    except Exception as exc:  # one inaccessible Sheet must not break the dashboard
        logger.warning("Dashboard Sheet read failed: customer=%s error=%s", target.id, type(exc).__name__)
        return None


def _tabs(db: Session, customers: list[Customer], periods: list[str]) -> dict[tuple[int, str], dict]:
    found = {}
    by_id = {c.id: c for c in customers}
    if not by_id:
        return found
    for period in periods:
        source = db.scalar(select(SheetReportSource).where(
            SheetReportSource.period == period, SheetReportSource.active.is_(True),
        ))
        snapshot = latest_snapshot(db, source.id) if source else None
        if not snapshot or not isinstance(snapshot.report, dict):
            continue
        links = db.scalars(select(SheetReportCustomerLink).where(
            SheetReportCustomerLink.source_id == source.id,
            SheetReportCustomerLink.customer_id.in_(by_id), SheetReportCustomerLink.active.is_(True),
        )).all()
        for link in links:
            customer = by_id[link.customer_id]
            url = (customer.public_sheet_url or customer.sheet_url or "").strip()
            if url:
                try:
                    if parse_spreadsheet_url(url) != source.spreadsheet_id:
                        continue
                except ValueError:
                    continue
            matches = [t for t in snapshot.report.get("customers", []) if isinstance(t, dict)
                       and t.get("sheet_id") == link.sheet_id and t.get("source_sheet") == link.source_title]
            if len(matches) == 1 and _valid_tab(matches[0], period):
                found[(customer.id, period)] = matches[0]
    pending_reads = []
    for customer in customers:
        if not (customer.public_sheet_url or customer.sheet_url or "").strip():
            continue
        target = SimpleNamespace(id=customer.id, name=customer.name, public_sheet_url=customer.public_sheet_url,
                                 sheet_url=customer.sheet_url, sheet_tab_name=customer.sheet_tab_name)
        pending_reads.extend((target, period) for period in periods if (customer.id, period) not in found)
    to_read = []
    for target, period in pending_reads:
        hit, cached_tab = _cached_direct(_direct_key(target, period))
        if not hit:
            to_read.append((target, period))
        elif cached_tab is not None:
            found[(target.id, period)] = cached_tab
    if to_read:
        with sheets_read_batch():
            # Nạp trước theo workbook: ~1 request metadata + 1 request gộp nhiều tab mỗi file Sheet.
            for period in dict.fromkeys(period for _, period in to_read):
                customer_sheets.prefetch_direct_sheet_tabs(
                    [target for target, p in to_read if p == period], period=period)
            pool = ThreadPoolExecutor(max_workers=SHEET_WORKERS)
            try:
                # Mỗi luồng cần ngữ cảnh riêng (ContextVar) để dùng chung cache của lượt này.
                futures = {pool.submit(contextvars.copy_context().run, _read_direct, target, period): (target, period)
                           for target, period in to_read}
                done, _ = wait(futures, timeout=SHEET_DEADLINE_SECONDS)
                for future in done:
                    target, period = futures[future]
                    tab = future.result()
                    _store_direct(_direct_key(target, period), tab)  # chưa xong kịp deadline thì không cache
                    if tab is not None:
                        found[(target.id, period)] = tab
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
    return found


def _sheet_spend(tab: dict, period: str, start: date, end: date) -> dict[str, Decimal] | None:
    if start.day == 1 and end.day == calendar.monthrange(end.year, end.month)[1]:
        total = _field(tab, "spend_vnd")
        if total is not None:
            return total
    # A monthly total cannot stand in for an arbitrary day range.
    days = [day for day in tab.get("daily", []) if start.isoformat() <= str(day.get("business_date") or "") <= end.isoformat()]
    if not days or any(not row.get("business_date") for row in tab.get("account_rows", [])):
        return None
    totals: dict[str, Decimal] = {}
    for day in days:
        vnd = _to_decimal(day.get("spend_vnd"))
        values = {"VND": vnd} if vnd is not None else {
            cur: _to_decimal(value) for cur, value in (day.get("spend_by_currency") or {}).items()
        }
        if not values or any(value is None for value in values.values()):
            return None
        for cur, value in values.items():
            totals[cur] = totals.get(cur, Decimal(0)) + value
    return totals


def _meta_spend(db: Session, customer: Customer, period: str, start: date, end: date) -> dict[str, Decimal] | None:
    from app.services.customer_campaign_spend import accounts_for_customer, uses_campaign_spend, customer_campaign_spend
    accounts = accounts_for_customer(db, customer.id)
    if not accounts:
        return None
    native = {}
    legacy_accounts = []
    for account in accounts:
        if uses_campaign_spend(db, account):
            split = customer_campaign_spend(db, account, customer.id, start, end)
            if not split.complete or split.unassigned:
                return None
            for cur, amount in split.by_currency.items():
                native[cur] = native.get(cur, Decimal(0)) + amount
        else:
            legacy_accounts.append(account)
    acts = {a.act_id.removeprefix("act_") for a in legacy_accounts}
    rows = db.execute(select(Campaign, SpendSnapshot, AdAccount.meta_ad_account_id)
        .join(SpendSnapshot, SpendSnapshot.campaign_id == Campaign.id)
        .join(AdAccount, AdAccount.id == Campaign.ad_account_id)
        .where(Campaign.customer_id == customer.id, Campaign.recognition_status == "CONFIRMED",
               AdAccount.meta_ad_account_id.in_(acts | {f"act_{a}" for a in acts}),
               Campaign.report_period_start >= start, Campaign.report_period_end <= end,
               SpendSnapshot.data_status == "VERIFIED", SpendSnapshot.source.in_([SOURCE_META_API, SOURCE_META_API_DATED]))
        .order_by(SpendSnapshot.snapshot_at.desc(), SpendSnapshot.id.desc())).all()
    latest = {}
    for campaign, snap, act in rows:
        latest.setdefault(campaign.id, (campaign, snap, act.removeprefix("act_")))
    if {act for _, _, act in latest.values()} != acts:
        return None
    configured = _configured_currencies(db, period)
    rates = {cur: rate for cur, rate in get_fx_rates_for_month(db, period).items() if cur in configured}
    full_month = start.day == 1 and end.day == calendar.monthrange(end.year, end.month)[1]
    by_day = {}
    for campaign, snap, act in latest.values():
        if campaign.report_period_start != campaign.report_period_end:
            continue
        synthetic = campaign.meta_campaign_id.startswith("daily_sync_")
        if synthetic and snap.source != SOURCE_META_API_DATED:
            continue
        by_day.setdefault((act, campaign.report_period_end), []).append((synthetic, snap))
    # Missing account-days are unknown, never zero.
    expected = {(act, start + timedelta(days=n)) for act in acts for n in range((end-start).days + 1)}
    if not full_month and set(by_day) != expected:
        return None
    if full_month:
        for act in acts:
            groups = {"monthly": {}, "daily": {}, "other": {}}
            for campaign, snap, owner_act in latest.values():
                if owner_act != act:
                    continue
                kind = "monthly" if campaign.meta_campaign_id.startswith("monthly_sync_") else (
                    "daily" if campaign.meta_campaign_id.startswith("daily_sync_") else "other")
                if kind == "daily" and snap.source != SOURCE_META_API_DATED:
                    continue
                cur = snap.currency.upper()
                groups[kind][cur] = groups[kind].get(cur, Decimal(0)) + Decimal(snap.spend_amount)
            if not any(groups.values()):
                return None
            # Như đối soát /customers: không cộng trùng monthly_sync với daily_sync.
            for cur in set().union(*groups.values()):
                amount = (max(groups["monthly"].get(cur, Decimal(0)), groups["daily"].get(cur, Decimal(0)))
                          if groups["monthly"] or groups["daily"] else groups["other"].get(cur, Decimal(0)))
                native[cur] = native.get(cur, Decimal(0)) + amount
    else:
        for group in by_day.values():
            chosen = [snap for synthetic, snap in group if synthetic] or [snap for _, snap in group]
            for snap in chosen:
                cur = snap.currency.upper()
                native[cur] = native.get(cur, Decimal(0)) + Decimal(snap.spend_amount)
    result = dict(native)
    vnd_total, missing = Decimal(0), False
    for cur, amount in native.items():
        vnd, no_fx = _convert_to_vnd(amount, cur, rates)
        vnd_total += vnd
        missing |= no_fx
    if not missing:
        result["VND"] = vnd_total
    else:
        result.pop("VND", None)  # tổng VND thiếu tỷ giá không phải tổng đã xác minh
    return result


def customer_finance(db: Session, start: date, end: date, *, allowed_customer_ids: set[int] | None = None) -> dict:
    query = select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.id)
    if allowed_customer_ids is not None:
        query = query.where(Customer.id.in_(allowed_customer_ids))
    customers = list(db.scalars(query))
    periods = []
    current = start.replace(day=1)
    while current <= end:
        periods.append(current.strftime("%Y-%m"))
        if current.year == end.year and current.month == end.month:
            break
        current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
    tabs = _tabs(db, customers, periods)
    budgets, spends, deltas = {}, {}, {}
    coverage = {"budget": 0, "spend": 0, "reconciliation": 0, "customers": len(customers)}
    for customer in customers:
        budget = _field(tabs.get((customer.id, periods[-1]), {}), "current_balance")
        if budget is not None:
            budgets[customer.id] = budget
            coverage["budget"] += 1
        spend, delta = {}, {}
        complete_spend = complete_delta = True
        for period in periods:
            first = date.fromisoformat(f"{period}-01")
            left, right = max(start, first), min(end, first.replace(day=calendar.monthrange(first.year, first.month)[1]))
            tab = tabs.get((customer.id, period))
            sheet = _sheet_spend(tab, period, left, right) if tab is not None else None
            if sheet is None:
                complete_spend = complete_delta = False
                continue
            meta = _meta_spend(db, customer, period, left, right)
            if meta is None or not set(sheet).issubset(meta):
                complete_delta = False
            for cur, value in sheet.items():
                spend[cur] = spend.get(cur, Decimal(0)) + value
                if meta is not None and cur in meta:
                    delta[cur] = delta.get(cur, Decimal(0)) + meta[cur] - value
        if complete_spend:
            spends[customer.id] = spend
            coverage["spend"] += 1
        if complete_delta:
            deltas[customer.id] = delta
            coverage["reconciliation"] += 1

    def total(values):
        result = {}
        for amounts in values.values():
            for cur, value in amounts.items():
                result[cur] = result.get(cur, Decimal(0)) + value
        return {cur: _money(value, cur) for cur, value in sorted(result.items())}

    def top(values, kind):
        grouped = {}
        for customer in customers:
            for cur, amount in values.get(customer.id, {}).items():
                if (kind == "debt" and amount < 0) or (kind == "surplus" and amount > 0) or (kind == "delta" and amount != 0):
                    grouped.setdefault(cur, []).append((customer, amount))
        return {cur: [{"customer_id": c.id, "customer_name": c.name, "amount": _money(amount, cur), "currency": cur}
                      for c, amount in sorted(rows, key=lambda row: (-abs(row[1]), row[0].id))[:3]]
                for cur, rows in sorted(grouped.items())}

    return {"date_from": start.isoformat(), "date_to": end.isoformat(), "budget_month": periods[-1],
            "budget_by_currency": total(budgets), "sheet_spend_by_currency": total(spends),
            "top_debt": top(budgets, "debt"), "top_surplus": top(budgets, "surplus"),
            "top_discrepancy": top(deltas, "delta"), "coverage": coverage,
            "generated_at": datetime.now(VN_TZ).isoformat()}


def customer_sheet_month(db: Session, customer: Customer, period: str) -> dict:
    """Chi tiêu tháng + số dư ngân sách đọc CHỈ từ `public_sheet_url` (Sheet khách xem), dùng chung cache 5 phút.

    Không bịa 0, không rơi sang Sheet nội bộ/`sheet_url`. status: OK | NO_SHEET | NO_MONTH_TAB.
    """
    url = (customer.public_sheet_url or "").strip()
    empty = {"period": period, "monthly_spend": None, "budget_balance": None, "source": "Sheet khách xem"}
    if not url:
        return {**empty, "status": "NO_SHEET"}
    target = SimpleNamespace(id=customer.id, name=customer.name, public_sheet_url=url, sheet_url=None,
                             sheet_tab_name=customer.sheet_tab_name)
    tab = _tabs(db, [target], [period]).get((customer.id, period))
    if tab is None:
        return {**empty, "status": "NO_MONTH_TAB"}
    first = date.fromisoformat(f"{period}-01")
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    spend = _sheet_spend(tab, period, first, last)
    balance = _field(tab, "current_balance")
    return {
        **empty, "status": "OK",
        "monthly_spend": {cur: _money(v, cur) for cur, v in spend.items()} if spend else None,
        "budget_balance": {cur: _money(v, cur) for cur, v in balance.items()} if balance else None,
    }
