"""Phân tích & báo cáo từ 3 nguồn đang hoạt động (D-118), không phụ thuộc Meta Marketing API.

1. Sheets đối soát — snapshot `SheetReportSnapshot` mới nhất của từng kỳ (tab khách → `daily`).
2. SMIT Sync — bảng `synced_ad_accounts` (LIVE/WARNING/DIE, chi tiêu tích lũy, BM chủ sở hữu).
3. Kho nguyên liệu — P&L từ `materials.build_report` (chỉ OWNER/ADMIN gọi được endpoint).

Mọi số tiền là `Decimal`, trả ra dạng chuỗi; không float, không trộn tiền tệ (không quy đổi).
Nguồn trống chỉ trống ở khối của nó, không chặn khối khác.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.sheet_reports import SheetReportSnapshot, SheetReportSource
from app.models.via import SyncedAdAccount
from app.services import materials as materials_svc

SRC_SHEETS = "Sheets đối soát"
SRC_SMIT = "SMIT / DB"
SRC_MATERIALS = "Kho nguyên liệu"
SRC_META = "Meta API"
NO_BM_LABEL = "Chưa gắn BM"
ALLOWED_DAYS = (7, 30, 90, 365)
_CENT = Decimal("0.01")
_VN = ZoneInfo("Asia/Ho_Chi_Minh")


def _dec(value: Any) -> Optional[Decimal]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value).strip().replace(",", ""))
    except Exception:
        return None
    return parsed if parsed.is_finite() else None


def _q(value: Decimal) -> str:
    return str(value.quantize(_CENT, rounding=ROUND_HALF_UP))


def window(days: int, today: Optional[date] = None) -> tuple[date, date]:
    end = today or datetime.now(timezone.utc).astimezone(_VN).date()
    return end - timedelta(days=days - 1), end


def _months(start: date, end: date) -> list[str]:
    out: list[str] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        out.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def _series(trend: dict[str, list[Decimal]]) -> list[dict[str, str]]:
    return [{"business_date": d, "spend": _q(v[0]), "fee": _q(v[1])} for d, v in sorted(trend.items())]


def _customers(cust: dict[str, list[Decimal]]) -> list[dict[str, str]]:
    ranked = sorted(cust.items(), key=lambda kv: kv[1][0], reverse=True)
    return [{"name": n, "spend": _q(v[0]), "fee": _q(v[1])} for n, v in ranked if v[0] != 0 or v[1] != 0]


# ------------------------------------------------------------------ 1. Sheets đối soát
def sheets_spend(db: Session, start: date, end: date, currency: str) -> dict[str, Any]:
    """Chi tiêu + phí dịch vụ theo ngày và theo khách, đúng một currency (không quy đổi)."""
    trend: dict[str, list[Decimal]] = {}
    cust: dict[str, list[Decimal]] = {}
    currencies: set[str] = set()
    read_at: Optional[datetime] = None
    periods_used: list[str] = []
    for period in _months(start, end):
        src = db.scalar(
            select(SheetReportSource)
            .where(SheetReportSource.period == period, SheetReportSource.active.is_(True))
            .order_by(SheetReportSource.id.desc())
            .limit(1)
        )
        snap = (
            db.scalar(
                select(SheetReportSnapshot)
                .where(SheetReportSnapshot.source_id == src.id)
                .order_by(SheetReportSnapshot.id.desc())
                .limit(1)
            )
            if src
            else None
        )
        if snap is None or not isinstance(snap.report, dict):
            continue
        periods_used.append(period)
        read_at = max(read_at, snap.read_at) if read_at and snap.read_at else (snap.read_at or read_at)
        for tab in snap.report.get("customers") or []:
            if not isinstance(tab, dict):
                continue
            name = str(tab.get("display_name") or tab.get("source_sheet") or "Không rõ")
            for day in tab.get("daily") or []:
                iso = str(day.get("business_date") or "")
                if not iso or iso < start.isoformat() or iso > end.isoformat():
                    continue
                spend_map = {k.upper(): v for k, v in (day.get("spend_by_currency") or {}).items()}
                currencies.update(k for k, v in spend_map.items() if _dec(v) is not None)
                spend = _dec(spend_map.get(currency))
                if spend is None and currency == "VND":
                    spend = _dec(day.get("spend_vnd"))  # cột F của tab đối soát là VND
                fee = _dec({k.upper(): v for k, v in (day.get("fee_by_currency") or {}).items()}.get(currency))
                if spend is None and fee is None:
                    continue
                for bucket, key in ((trend, iso), (cust, name)):
                    slot = bucket.setdefault(key, [Decimal(0), Decimal(0)])
                    slot[0] += spend or Decimal(0)
                    slot[1] += fee or Decimal(0)
    total_spend = sum((v[0] for v in trend.values()), Decimal(0))
    total_fee = sum((v[1] for v in trend.values()), Decimal(0))
    return {
        "source": SRC_SHEETS,
        "has_data": bool(trend),
        "currency": currency,
        "available_currencies": sorted(currencies),
        "periods": periods_used,
        "read_at": read_at.isoformat() if read_at else None,
        "total_spend": _q(total_spend),
        "total_fee": _q(total_fee),
        "trend": _series(trend),
        "by_customer": _customers(cust),
    }


def meta_spend(db: Session, start: date, end: date, currency: str) -> Optional[dict[str, Any]]:
    """Chỉ trả khi Meta đang LIVE và có số; ngược lại None (không dùng dữ liệu mock)."""
    from app.services import reports

    try:
        if reports.meta_connector_mode(db) != "live":
            return None
        daily = reports.daily_spend_rows(db, date_from=start, date_to=end)
    except Exception:
        return None
    trend: dict[str, list[Decimal]] = {}
    cust: dict[str, list[Decimal]] = {}
    for row in daily["rows"]:
        spend = _dec((row.get("meta_by_currency") or {}).get(currency))
        fee = _dec((row.get("fee_by_currency") or {}).get(currency))
        if spend is None and fee is None:
            continue
        for bucket, key in ((trend, row["business_date"]), (cust, row.get("customer_name") or "Chưa gán khách")):
            slot = bucket.setdefault(key, [Decimal(0), Decimal(0)])
            slot[0] += spend or Decimal(0)
            slot[1] += fee or Decimal(0)
    if not trend:
        return None
    return {
        "source": SRC_META,
        "currency": currency,
        "total_spend": _q(sum((v[0] for v in trend.values()), Decimal(0))),
        "total_fee": _q(sum((v[1] for v in trend.values()), Decimal(0))),
        "trend": _series(trend),
        "by_customer": _customers(cust),
    }


# ------------------------------------------------------------------ 2. SMIT Sync
def smit_overview(db: Session, currency: str) -> dict[str, Any]:
    accounts = db.scalars(select(SyncedAdAccount)).all()
    counts = {"LIVE": 0, "WARNING": 0, "DIE": 0, "OTHER": 0}
    reasons: dict[str, int] = {}
    die_rows: list[dict[str, Any]] = []
    bms: dict[str, dict[str, Any]] = {}
    for acc in accounts:
        status = str(acc.status_dot or "").upper()
        counts[status if status in counts else "OTHER"] += 1
        reason = str(acc.disable_reason or "NONE").upper()
        if status == "DIE":
            if reason != "NONE":
                reasons[reason] = reasons.get(reason, 0) + 1
            if len(die_rows) < 10:
                die_rows.append({"act_id": acc.act_id, "name": acc.name, "disable_reason": reason})
        if str(acc.currency or "").upper() != currency:
            continue
        spend = _dec(acc.total_spend) or Decimal(0)
        bm_id = (acc.owner_bm_id or "").strip()
        bm_name = (acc.owner_bm_name or "").strip()
        key = bm_id or bm_name or NO_BM_LABEL
        slot = bms.setdefault(key, {"bm_id": bm_id or None, "name": bm_name or bm_id or NO_BM_LABEL, "spend": Decimal(0), "accounts": 0})
        slot["spend"] += spend
        slot["accounts"] += 1
    rows = sorted(bms.values(), key=lambda r: r["spend"], reverse=True)
    return {
        "source": SRC_SMIT,
        "has_data": bool(accounts),
        "currency": currency,
        "total_accounts": len(accounts),
        "status_counts": counts,
        "disable_reasons": [{"reason": k, "count": v} for k, v in sorted(reasons.items(), key=lambda kv: kv[1], reverse=True)],
        "die_accounts": die_rows,
        "bm_spend": [
            {"bm_id": r["bm_id"], "name": r["name"], "spend": _q(r["spend"]), "accounts": r["accounts"]}
            for r in rows
            if r["spend"] != 0
        ],
    }


# ------------------------------------------------------------------ 3. Kho nguyên liệu
def materials_pnl(db: Session, start: date, end: date) -> dict[str, Any]:
    """Cộng P&L các tháng chạm cửa sổ (kho nguyên liệu ghi theo `month_key`, không theo ngày)."""
    keys = _months(start, end)
    totals = {k: Decimal(0) for k in ("rev_usd", "paid_usd", "debt_usd", "purchase_vnd", "purchase_usd", "exp_usd", "exp_vnd")}
    for key in keys:
        rep = materials_svc.build_report(db, key, materials_svc.get_rate(db, key))
        totals["rev_usd"] += Decimal(rep["total_revenue_usd"])
        totals["paid_usd"] += Decimal(rep["paid_revenue_usd"])
        totals["debt_usd"] += Decimal(rep["unpaid_debt_usd"])
        totals["purchase_vnd"] += Decimal(rep["total_purchase_vnd"])
        totals["purchase_usd"] += Decimal(rep["total_purchase_usd"])
        totals["exp_usd"] += Decimal(rep["expected_profit_usd"])
        totals["exp_vnd"] += Decimal(rep["expected_profit_vnd"])
    margin = materials_svc._ratio_pct(totals["exp_usd"], totals["purchase_usd"])
    has_data = any(totals[k] != 0 for k in ("rev_usd", "purchase_vnd"))
    return {
        "source": SRC_MATERIALS,
        "has_data": has_data,
        "months": keys,
        "total_revenue_usd": str(materials_svc.q_usd(totals["rev_usd"])),
        "paid_revenue_usd": str(materials_svc.q_usd(totals["paid_usd"])),
        "unpaid_debt_usd": str(materials_svc.q_usd(totals["debt_usd"])),
        "total_purchase_vnd": str(materials_svc.q_vnd(totals["purchase_vnd"])),
        "expected_profit_vnd": str(materials_svc.q_vnd(totals["exp_vnd"])),
        "profit_margin_pct": str(margin) if margin is not None else None,
    }


def overview(db: Session, days: int, currency: str, *, include_materials: bool) -> dict[str, Any]:
    start, end = window(days)
    sheets = sheets_spend(db, start, end, currency)
    meta = meta_spend(db, start, end, currency)
    return {
        "window": {"from": start.isoformat(), "to": end.isoformat(), "days": days},
        "currency": currency,
        "spend": {"preferred": "meta" if meta else "sheets", "sheets": sheets, "meta": meta},
        "smit": smit_overview(db, currency),
        "materials": materials_pnl(db, start, end) if include_materials else None,
    }
