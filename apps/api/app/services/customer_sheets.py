"""Customer balances from explicitly linked, saved Sheets snapshots."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.connectors.sheets import SheetsAPIError
from app.models.ad_account import AdAccountAssignment
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportClosure, SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource, SheetReportSyncAttempt
from app.services.sheet_report_store import latest_snapshot


def _latest_non_empty_snapshot(session: Session, source_id: int) -> SheetReportSnapshot | None:
    """Ưu tiên snapshot mới nhất có dữ liệu tab khách hàng (tránh bị snapshot PARTIAL 0 tab che mất)."""
    latest = latest_snapshot(session, source_id)
    if latest is not None and (latest.report or {}).get("customers"):
        return latest
    recent = session.scalars(
        select(SheetReportSnapshot)
        .where(SheetReportSnapshot.source_id == source_id)
        .order_by(SheetReportSnapshot.id.desc())
        .limit(10)
    ).all()
    for snap in recent:
        if (snap.report or {}).get("customers"):
            return snap
    return latest


def customer_sheets_overview(session: Session, source: SheetReportSource) -> dict:
    snapshot = _latest_non_empty_snapshot(session, source.id)
    closure = session.scalar(select(SheetReportClosure).where(SheetReportClosure.source_id == source.id))
    last_attempt = session.scalar(
        select(SheetReportSyncAttempt).where(SheetReportSyncAttempt.source_id == source.id)
        .order_by(SheetReportSyncAttempt.id.desc()).limit(1)
    )
    customers = session.scalars(select(Customer).order_by(Customer.name, Customer.id)).all()
    links = session.scalars(select(SheetReportCustomerLink).where(
        SheetReportCustomerLink.source_id == source.id, SheetReportCustomerLink.active.is_(True),
    )).all()
    links_by_customer = {link.customer_id: link for link in links}
    tabs = snapshot.report.get("customers", []) if snapshot else []
    now = datetime.now(timezone.utc)
    assignments = session.scalars(select(AdAccountAssignment).where(
        AdAccountAssignment.valid_from <= now,
        or_(AdAccountAssignment.valid_to.is_(None), AdAccountAssignment.valid_to > now),
    )).all()
    by_account: dict[int, list[AdAccountAssignment]] = defaultdict(list)
    for assignment in assignments:
        by_account[assignment.ad_account_id].append(assignment)
    account_counts: dict[int, int] = defaultdict(int)
    conflicts: dict[int, int] = defaultdict(int)
    for group in by_account.values():
        if len(group) == 1:
            account_counts[group[0].customer_id] += 1
        else:
            for customer_id in {item.customer_id for item in group}:
                conflicts[customer_id] += 1
    result = []
    for customer in customers:
        link = links_by_customer.get(customer.id)
        matches = [tab for tab in tabs if link and tab.get("sheet_id") == link.sheet_id]
        tab = matches[0] if len(matches) == 1 and matches[0].get("source_sheet") == link.source_title else None
        if not snapshot:
            state = "NO_SNAPSHOT"
        elif not link:
            state = "UNLINKED"
        elif not tab:
            state = "LINK_REVIEW"
        elif tab.get("profile_status") in {"SOURCE_ERROR", "STRUCTURE_ERROR"}:
            state = "SOURCE_ERROR"
        else:
            state = "LINKED"
        totals = tab.get("tab_source_totals", {}) if tab and state == "LINKED" else {}
        def value(field: str) -> str | None:
            return (totals.get(field) or {}).get("value")
        balance = value("current_balance")
        threshold = customer.budget_alert_threshold_vnd
        result.append({
            "customer_id": customer.id, "name": customer.name, "link_status": state,
            "source_sheet": tab.get("source_sheet") if tab else link.source_title if link else None,
            "budget_deposits_vnd": value("budget_deposits_vnd"), "spend_vnd": value("spend_vnd"),
            "fee": value("fee"), "current_balance": balance,
            "budget_alert_threshold_vnd": str(threshold) if threshold is not None else None,
            "low_balance": balance is not None and threshold is not None and Decimal(balance) <= threshold,
            "account_count": account_counts[customer.id], "conflicting_accounts": conflicts[customer.id],
            "data_status": tab.get("completeness_status") if tab else None,
        })
    return {
        "source_id": source.id, "source_name": source.name, "period": source.period,
        "source_active": source.active,
        "snapshot_id": snapshot.id if snapshot else None,
        "read_at": snapshot.read_at if snapshot else None,
        "quality": snapshot.quality if snapshot else None,
        "closed_snapshot_id": closure.snapshot_id if closure else None,
        "last_attempt": {"status": last_attempt.status, "error": last_attempt.error} if last_attempt else None,
        "customers": result,
    }


SYSTEM_TAB_NAMES = {
    "TONG", "TONG HOP", "SUMMARY", "OVERVIEW", "TEMPLATE", "MAU",
    "DATA", "CONFIG", "LOG", "LOGS", "TEST", "BACKUP", "SHEET1", "SHEET2", "SHEET3",
    "BANG TONG", "BAO CAO TONG", "DASHBOARD", "HUONG DAN", "NOTE", "NOTES",
}
_MONTH_SUFFIX_PARENS_RE = None
_MONTH_SUFFIX_PLAIN_RE = None


def normalize_tab_name(raw: str) -> str:
    """Chuẩn hóa tên tab Google Sheet: bỏ dấu tiếng Việt, viết hoa, bỏ hậu tố tháng/năm."""
    import re
    import unicodedata

    text = str(raw or "").strip()
    if not text:
        return ""
    text = text.replace("Đ", "D").replace("đ", "d")
    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text)
        if unicodedata.category(ch) != "Mn"
    )
    text = text.upper()
    for _ in range(3):
        updated = re.sub(
            r"[\s_\-]*\(\s*(?:T?\d{1,2}[./-]\d{2,4}|\d{4}[./-]\d{1,2}|T\d{1,2})\s*\)\s*$",
            "",
            text,
        )
        updated = re.sub(
            r"[\s_\-]+(?:T\d{1,2}(?:[./-]\d{2,4})?|\d{1,2}[./-]\d{2,4}|\d{4}[./-]\d{1,2})\s*$",
            "",
            updated,
        )
        if updated == text:
            break
        text = updated
    text = re.sub(r"[\s_\-]+", " ", text).strip()
    return text


def auto_link_customer_tabs(
    session: Session,
    source: SheetReportSource,
    *,
    actor: str = "auto_link",
) -> dict:
    """Tự động nhận diện và gán tab Google Sheet vào customer_id (3 lớp: kỳ trước -> tên khách -> loại trừ hệ thống)."""
    import re
    from app.models.sheet_reports import SheetReportTabDismissal

    snapshot = latest_snapshot(session, source.id)
    tabs = (snapshot.report.get("customers") or []) if snapshot else []
    if not tabs:
        return {
            "source_id": source.id,
            "linked_from_previous": 0,
            "linked_by_name": 0,
            "total_auto_linked": 0,
            "dismissed_count": 0,
            "unmatched_count": 0,
            "unmatched_tabs": [],
        }

    existing_links = {
        item.sheet_id: item
        for item in session.scalars(
            select(SheetReportCustomerLink).where(
                SheetReportCustomerLink.source_id == source.id,
                SheetReportCustomerLink.active.is_(True),
            )
        ).all()
    }
    existing_dismissals = {
        item.sheet_id: item
        for item in session.scalars(
            select(SheetReportTabDismissal).where(
                SheetReportTabDismissal.source_id == source.id,
                SheetReportTabDismissal.active.is_(True),
            )
        ).all()
    }
    used_customer_ids = {item.customer_id for item in existing_links.values()}

    # Ưu tiên 1: Kế thừa liên kết từ các nguồn/tháng trước đó
    active_customers = session.scalars(
        select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.id)
    ).all()
    active_customer_ids = {c.id for c in active_customers}

    prev_link_by_norm: dict[str, int] = {}
    for prev in session.scalars(
        select(SheetReportCustomerLink)
        .where(
            SheetReportCustomerLink.source_id != source.id,
            SheetReportCustomerLink.active.is_(True),
        )
        .order_by(SheetReportCustomerLink.id.desc())
    ).all():
        if prev.customer_id not in active_customer_ids:
            continue
        norm = normalize_tab_name(prev.source_title)
        if norm and norm not in prev_link_by_norm:
            prev_link_by_norm[norm] = prev.customer_id

    prev_dismissed_norms = {
        normalize_tab_name(item.source_title)
        for item in session.scalars(
            select(SheetReportTabDismissal).where(
                SheetReportTabDismissal.source_id != source.id,
                SheetReportTabDismissal.active.is_(True),
            )
        ).all()
        if normalize_tab_name(item.source_title)
    }

    # Ưu tiên 2: Khớp trực tiếp Customer.name (chỉ nhận khi khớp duy nhất 1 khách)
    customers_by_norm: dict[str, list[int]] = {}
    for c in active_customers:
        norm = normalize_tab_name(c.name)
        if norm:
            customers_by_norm.setdefault(norm, []).append(c.id)

    linked_from_previous = 0
    linked_by_name = 0
    dismissed_count = 0
    unmatched_tabs: list[dict] = []

    for tab in tabs:
        sheet_id = tab.get("sheet_id")
        title = str(tab.get("source_sheet") or "").strip()
        if sheet_id is None:
            continue
        # An toàn: không bao giờ ghi đè tab đã gán hoặc đã đánh dấu bỏ qua
        if sheet_id in existing_links or sheet_id in existing_dismissals:
            continue

        norm = normalize_tab_name(title)
        # Ưu tiên 3: Tự loại trừ tab hệ thống/tổng hợp hoặc đã bỏ qua ở kỳ trước
        if (
            not norm
            or norm in SYSTEM_TAB_NAMES
            or re.fullmatch(r"SHEET\d+", norm)
            or norm in prev_dismissed_norms
        ):
            session.add(
                SheetReportTabDismissal(
                    source_id=source.id,
                    sheet_id=sheet_id,
                    source_title=title,
                    active=True,
                    actor=actor,
                )
            )
            existing_dismissals[sheet_id] = True  # type: ignore[assignment]
            dismissed_count += 1
            continue

        if tab.get("profile_status") in {"SOURCE_ERROR", "STRUCTURE_ERROR"}:
            unmatched_tabs.append({"sheet_id": sheet_id, "source_sheet": title})
            continue

        # Ưu tiên 1: Kế thừa từ kỳ trước
        prev_cid = prev_link_by_norm.get(norm)
        if prev_cid is not None and prev_cid not in used_customer_ids:
            session.add(
                SheetReportCustomerLink(
                    source_id=source.id,
                    sheet_id=sheet_id,
                    source_title=title,
                    customer_id=prev_cid,
                    active=True,
                )
            )
            if source.spreadsheet_id:
                cust_row = session.get(Customer, prev_cid)
                if cust_row is not None:
                    cust_row.internal_sheet_url = f"https://docs.google.com/spreadsheets/d/{source.spreadsheet_id}/edit#gid={sheet_id}"
                    cust_row.internal_sheet_tab_name = title[:255]
            used_customer_ids.add(prev_cid)
            existing_links[sheet_id] = True  # type: ignore[assignment]
            linked_from_previous += 1
            continue

        # Ưu tiên 2: Khớp trực tiếp Customer.name
        matched_ids = customers_by_norm.get(norm, [])
        if len(matched_ids) == 1 and matched_ids[0] not in used_customer_ids:
            session.add(
                SheetReportCustomerLink(
                    source_id=source.id,
                    sheet_id=sheet_id,
                    source_title=title,
                    customer_id=matched_ids[0],
                    active=True,
                )
            )
            if source.spreadsheet_id:
                cust_row = session.get(Customer, matched_ids[0])
                if cust_row is not None:
                    cust_row.internal_sheet_url = f"https://docs.google.com/spreadsheets/d/{source.spreadsheet_id}/edit#gid={sheet_id}"
                    cust_row.internal_sheet_tab_name = title[:255]
            used_customer_ids.add(matched_ids[0])
            existing_links[sheet_id] = True  # type: ignore[assignment]
            linked_by_name += 1
            continue

        unmatched_tabs.append({"sheet_id": sheet_id, "source_sheet": title})

    session.flush()
    return {
        "source_id": source.id,
        "linked_from_previous": linked_from_previous,
        "linked_by_name": linked_by_name,
        "total_auto_linked": linked_from_previous + linked_by_name,
        "dismissed_count": dismissed_count,
        "unmatched_count": len(unmatched_tabs),
        "unmatched_tabs": unmatched_tabs,
    }


def sync_internal_sheet_links(
    session: Session,
    *,
    source_id: int | None = None,
    connector: Any | None = None,
    month: int | None = None,
) -> dict[str, Any]:
    """Đọc các tab đang hiện (hidden=False) trên Sheet Nội bộ khớp '{Tên khách} T{Tháng}' và tự động gắn Customer.internal_sheet_url."""
    import re
    from zoneinfo import ZoneInfo
    from app.connectors.sheets import GoogleSheetsConnector
    from app.services.teams import _pick_best_tab_for_customer

    source = _resolve_active_source(session, source_id)
    if source is None or not (source.spreadsheet_id or "").strip():
        return {
            "source_id": source.id if source else None,
            "updated_count": 0,
            "matched_count": 0,
            "hidden_tabs_skipped": 0,
            "matched": [],
            "unmatched_customers": [],
            "error": "Chưa có nguồn Sheet Nội bộ đang hoạt động.",
        }

    target_month = month
    if target_month is None and source.period:
        m = re.match(r"^\d{4}-(\d{1,2})$", source.period.strip())
        if m:
            parsed_m = int(m.group(1))
            if 1 <= parsed_m <= 12:
                target_month = parsed_m
    if target_month is None:
        target_month = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).month

    raw_tabs: list[dict[str, Any]] = []
    source_mode = "google_sheets"
    try:
        conn = connector or GoogleSheetsConnector(spreadsheet_id=source.spreadsheet_id, use_mock=False)
        raw_tabs = conn.list_sheets()
    except Exception as exc:
        if connector is not None:
            raise
        snap = _latest_non_empty_snapshot(session, source.id)
        if snap and isinstance(snap.report, dict):
            source_mode = "snapshot_fallback"
            raw_tabs = [
                {
                    "sheet_id": item.get("sheet_id"),
                    "title": item.get("source_sheet"),
                    "hidden": bool(item.get("hidden", False)),
                }
                for item in (snap.report.get("customers") or [])
            ]
        else:
            return {
                "source_id": source.id,
                "updated_count": 0,
                "matched_count": 0,
                "hidden_tabs_skipped": 0,
                "matched": [],
                "unmatched_customers": [],
                "error": str(exc),
            }

    hidden_tabs_skipped = sum(1 for t in raw_tabs if bool(t.get("hidden", False)))
    visible_tabs = [
        t for t in raw_tabs
        if not bool(t.get("hidden", False)) and t.get("sheet_id") is not None
    ]

    active_customers = session.scalars(
        select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.name, Customer.id)
    ).all()

    existing_links_by_cid = {
        lk.customer_id: lk
        for lk in session.scalars(
            select(SheetReportCustomerLink).where(
                SheetReportCustomerLink.source_id == source.id,
                SheetReportCustomerLink.active.is_(True),
            )
        ).all()
    }
    used_sheet_ids = {lk.sheet_id for lk in existing_links_by_cid.values()}

    matched: list[dict[str, Any]] = []
    unmatched_customers: list[str] = []
    updated_count = 0

    for cust in active_customers:
        best_tab = _pick_best_tab_for_customer(visible_tabs, cust.name, int(target_month))
        if best_tab is None:
            unmatched_customers.append(cust.name)
            continue

        gid = best_tab["sheet_id"]
        tab_title = str(best_tab.get("title") or "").strip()
        internal_url = f"https://docs.google.com/spreadsheets/d/{source.spreadsheet_id}/edit#gid={gid}"

        if cust.internal_sheet_url != internal_url or cust.internal_sheet_tab_name != tab_title[:255]:
            cust.internal_sheet_url = internal_url
            cust.internal_sheet_tab_name = tab_title[:255]
            updated_count += 1

        if cust.id not in existing_links_by_cid and gid not in used_sheet_ids:
            session.add(
                SheetReportCustomerLink(
                    source_id=source.id,
                    sheet_id=gid,
                    source_title=tab_title,
                    customer_id=cust.id,
                    active=True,
                )
            )
            used_sheet_ids.add(gid)

        matched.append({
            "customer_id": cust.id,
            "customer_name": cust.name,
            "tab_title": tab_title,
            "gid": gid,
            "internal_sheet_url": internal_url,
        })

    session.flush()
    return {
        "source_id": source.id,
        "source_name": source.name,
        "period": source.period,
        "target_month": target_month,
        "source_mode": source_mode,
        "hidden_tabs_skipped": hidden_tabs_skipped,
        "matched_count": len(matched),
        "updated_count": updated_count,
        "matched": matched,
        "unmatched_customers": unmatched_customers,
    }


def parse_flexible_sheet_date(raw: Any, default_year: Optional[int] = None) -> Optional[str]:
    """Parse linh hoạt các định dạng ngày trên Google Sheets: 1/12, 01/12, 1/12/2026, 01/12/2026, 1-12, 2026-12-01 và serial date."""
    import re as _re
    from datetime import date as _date, datetime as _datetime, timedelta as _timedelta
    from decimal import Decimal as _Decimal
    from zoneinfo import ZoneInfo as _ZoneInfo

    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, _date) and not isinstance(raw, _datetime):
        return raw.isoformat()
    if isinstance(raw, _datetime):
        return raw.date().isoformat()
    if isinstance(raw, (int, float, _Decimal)):
        try:
            serial = int(float(raw))
            if 20000 <= serial <= 90000:
                return (_datetime(1899, 12, 30) + _timedelta(days=serial)).date().isoformat()
        except (OverflowError, ValueError):
            return None
        return None

    text = str(raw).strip()
    if not text:
        return None

    # Serial dạng chuỗi số thuần (vd "46357")
    if _re.fullmatch(r"\d{5}(?:\.\d+)?", text):
        try:
            serial = int(float(text))
            if 20000 <= serial <= 90000:
                return (_datetime(1899, 12, 30) + _timedelta(days=serial)).date().isoformat()
        except (OverflowError, ValueError):
            pass

    # ISO YYYY-MM-DD (hoặc YYYY/MM/DD)
    m_iso = _re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s].*)?$", text)
    if m_iso:
        try:
            return _date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
        except ValueError:
            return None

    # DD/MM/YYYY hoặc D/M/YYYY hoặc DD-MM-YYYY
    # Chấp nhận dấu chấm ("18.12.2026") và hậu tố giờ ("18/12/2026 0:00:00") do Sheets xuất ra.
    m_dmy = _re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})(?:[T\s]+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp][Mm])?)?$", text)
    if m_dmy:
        d_val, m_val, y_val = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if y_val < 100:
            y_val += 2000
        try:
            return _date(y_val, m_val, d_val).isoformat()
        except ValueError:
            return None

    # D/M, DD/MM, D-M, DD-MM (không có năm)
    m_dm = _re.match(r"^(\d{1,2})[-/.](\d{1,2})$", text)
    if m_dm:
        d_val, m_val = int(m_dm.group(1)), int(m_dm.group(2))
        yr = default_year or _datetime.now(_ZoneInfo("Asia/Ho_Chi_Minh")).year
        try:
            return _date(yr, m_val, d_val).isoformat()
        except ValueError:
            return None

    return None


def format_plain_account_id(raw: Any) -> str:
    """Bỏ tiền tố act_ khi hiển thị ID TKQC cho người dùng."""
    text = str(raw or "").strip()
    if text.lower().startswith("act_"):
        text = text[4:].strip()
    return text


def _raw_to_plain_str(raw: Any) -> str:
    """Chuyển giá trị ô Google Sheets (kể cả Decimal/float lớn) thành chuỗi nguyên vẹn, tránh 1.15E+15."""
    from decimal import Decimal, InvalidOperation

    if raw is None:
        return ""
    if isinstance(raw, bool):
        return ""
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            return ""
        f_str = format(raw, "f")
        return f_str.rstrip("0").rstrip(".") if "." in f_str else f_str
    if isinstance(raw, float):
        try:
            d = Decimal(str(raw))
            if not d.is_finite():
                return ""
            f_str = format(d, "f")
            return f_str.rstrip("0").rstrip(".") if "." in f_str else f_str
        except (InvalidOperation, ValueError):
            return str(raw).strip()
    return str(raw).strip()


def normalize_act_id(raw: Any) -> str | None:
    """Chuẩn hóa ID TKQC từ cột C4:C: bỏ khoảng trắng, dấu nháy, tiền tố act_; yêu cầu >= 8 chữ số."""
    import re

    text = _raw_to_plain_str(raw).strip().strip("'\"").strip()
    if not text:
        return None
    if text.lower().startswith("act_"):
        text = text[4:].strip()
    if not re.fullmatch(r"\d{8,}", text):
        return None
    return text


def extract_act_ids_from_cell(raw: Any) -> list[str]:
    """Trích xuất 1 hoặc nhiều ID TKQC từ 1 ô (phân tách bởi dấu phẩy, xuống dòng, khoảng trắng, /, ;)."""
    import re

    text = _raw_to_plain_str(raw)
    if not text:
        return []
    direct = normalize_act_id(text)
    if direct:
        return [direct]
    out: list[str] = []
    seen: set[str] = set()
    for token in re.split(r"[\s,;|\n\r/]+", text):
        norm = normalize_act_id(token)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def extract_c4_act_ids_from_tab(tab: dict | None) -> list[str]:
    """Trích xuất danh sách ID TKQC hợp lệ từ cột C (dòng >= 4) của tab khách hàng (không dừng ở ô trống)."""
    if not tab:
        return []
    seen: set[str] = set()
    result: list[str] = []

    def _add(raw_val: Any) -> None:
        for norm in extract_act_ids_from_cell(raw_val):
            if norm not in seen:
                seen.add(norm)
                result.append(norm)

    for raw_id in tab.get("c4_act_ids") or []:
        _add(raw_id)
    for row in tab.get("account_rows") or []:
        row_num = row.get("row_number")
        if row_num is not None and row_num < 4:
            continue
        _add(row.get("account_id"))
    for row_vals in (tab.get("rows") or [])[3:]:
        if isinstance(row_vals, (list, tuple)) and len(row_vals) > 2:
            _add(row_vals[2])
    return result


def _extract_c4_ids_from_values(values: list[list[Any]]) -> list[str]:
    """Quét hết toàn bộ cột C4:C (tuyệt đối không dừng sớm khi gặp ô trống giữa chừng)."""
    seen: set[str] = set()
    result: list[str] = []
    for row in values or []:
        if not row:
            continue
        for norm in extract_act_ids_from_cell(row[0]):
            if norm not in seen:
                seen.add(norm)
                result.append(norm)
    return result


def _resolve_active_source(session: Session, source_id: int | None = None) -> SheetReportSource | None:
    from app.models.sheet_reports import SheetReportSettings

    if source_id is not None:
        return session.get(SheetReportSource, source_id)
    settings_row = session.get(SheetReportSettings, 1)
    if settings_row and settings_row.default_source_id:
        src = session.get(SheetReportSource, settings_row.default_source_id)
        if src and src.active:
            return src
    return session.scalar(
        select(SheetReportSource)
        .where(SheetReportSource.active.is_(True))
        .order_by(SheetReportSource.period.desc(), SheetReportSource.id.desc())
        .limit(1)
    )


def _classify_c4_ids(
    session: Session,
    customer_id: int,
    c4_ids: list[str],
) -> dict:
    from app.models.via import SyncedAdAccount

    if not c4_ids:
        return {
            "suggested_account_ids": [],
            "unassigned_in_db": [],
            "already_matched": [],
            "conflicts": [],
            "missing_in_system": [],
            "synced_by_act": {},
        }

    candidates = list({cid for cid in c4_ids} | {f"act_{cid}" for cid in c4_ids})
    accounts = session.scalars(
        select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_(candidates))
    ).all()
    synced_by_act: dict[str, SyncedAdAccount] = {}
    other_cids: set[int] = set()
    for acc in accounts:
        norm = normalize_act_id(acc.act_id) or str(acc.act_id).replace("act_", "").strip()
        synced_by_act[norm] = acc
        if acc.customer_id is not None and acc.customer_id != customer_id:
            other_cids.add(acc.customer_id)

    cust_names = (
        {
            c.id: c.name
            for c in session.scalars(select(Customer).where(Customer.id.in_(list(other_cids)))).all()
        }
        if other_cids
        else {}
    )

    suggested_account_ids: list[str] = []
    unassigned_in_db: list[dict] = []
    already_matched: list[dict] = []
    conflicts: list[dict] = []
    missing_in_system: list[str] = []

    for cid in c4_ids:
        acc = synced_by_act.get(cid)
        if acc is None:
            missing_in_system.append(cid)
            continue
        if acc.customer_id is None:
            suggested_account_ids.append(cid)
            unassigned_in_db.append({
                "act_id": cid,
                "name": acc.name,
                "status_dot": acc.status_dot,
            })
        elif acc.customer_id == customer_id:
            suggested_account_ids.append(cid)
            already_matched.append({
                "act_id": cid,
                "name": acc.name,
                "status_dot": acc.status_dot,
            })
        else:
            conflicts.append({
                "act_id": cid,
                "name": acc.name,
                "current_customer_id": acc.customer_id,
                "current_customer_name": cust_names.get(acc.customer_id, f"#{acc.customer_id}"),
            })

    return {
        "suggested_account_ids": suggested_account_ids,
        "unassigned_in_db": unassigned_in_db,
        "already_matched": already_matched,
        "conflicts": conflicts,
        "missing_in_system": missing_in_system,
        "synced_by_act": synced_by_act,
    }


def _merge_c4_ids(*lists: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for items in lists:
        for item in items:
            if item and item not in seen:
                seen.add(item)
                out.append(item)
    return out


def _sheet_c4_range(title: str) -> str:
    escaped = str(title).replace("'", "''")
    return f"'{escaped}'!C4:C"


def _batch_read_source_c4_ids(
    source: SheetReportSource | None,
    links_by_cid: dict[int, SheetReportCustomerLink],
    tabs_by_sheet: dict[Any, dict],
    errors: list[dict[str, Any]],
) -> dict[int, list[str]]:
    """Đọc bổ sung C4:C qua batchGet cho các tab chưa có c4_act_ids trong snapshot cũ."""
    if source is None or not getattr(source, "spreadsheet_id", None):
        return {}
    pending: list[tuple[int, str, str]] = []
    for cid, lk in links_by_cid.items():
        tab = tabs_by_sheet.get(lk.sheet_id)
        if tab is not None and "c4_act_ids" in tab:
            continue
        tab_title = (tab.get("source_sheet") if tab else None) or lk.source_title
        if not tab_title:
            continue
        pending.append((cid, tab_title, _sheet_c4_range(tab_title)))
    if not pending:
        return {}

    from app.connectors.sheets import GoogleSheetsConnector

    out: dict[int, list[str]] = {}
    try:
        conn = GoogleSheetsConnector(spreadsheet_id=source.spreadsheet_id, use_mock=False)
        values_by_range = conn.batch_get_values(
            [rng for _, _, rng in pending],
            value_render_option="UNFORMATTED_VALUE",
        )
        for cid, _, rng in pending:
            out[cid] = _extract_c4_ids_from_values(values_by_range.get(rng) or [])
    except Exception as exc:
        errors.append({
            "source_id": source.id,
            "source": "sheet_report_source_batch_get",
            "error": str(exc),
        })
    return out


def _batch_read_direct_c4_ids(
    customers: list[Customer],
    errors: list[dict[str, Any]],
) -> dict[int, list[str]]:
    """Đọc C4:C từ public_sheet_url / sheet_url của nhiều khách hàng, gom theo spreadsheet_id bằng batchGet."""
    targets = [
        c for c in customers
        if (c.public_sheet_url or "").strip() or (c.sheet_url or "").strip()
    ]
    if not targets:
        return {}

    # Hỗ trợ test monkeypatch read_customer_direct_sheet_tab
    if read_customer_direct_sheet_tab is not _ORIG_READ_CUSTOMER_DIRECT_SHEET_TAB:
        out: dict[int, list[str]] = {}
        for cust in targets:
            try:
                res = read_customer_direct_sheet_tab(cust)
                out[cust.id] = extract_c4_act_ids_from_tab(res.get("tab"))
            except Exception as exc:
                errors.append({
                    "customer_id": cust.id,
                    "customer_name": cust.name,
                    "source": "public_sheet_url",
                    "error": str(exc),
                })
        return out

    from app.connectors.sheets import GoogleSheetsConnector, parse_spreadsheet_url

    by_spreadsheet: dict[str, list[Customer]] = {}
    for cust in targets:
        raw_url = (cust.public_sheet_url or cust.sheet_url or "").strip()
        try:
            sid = parse_spreadsheet_url(raw_url)
            by_spreadsheet.setdefault(sid, []).append(cust)
        except Exception as exc:
            errors.append({
                "customer_id": cust.id,
                "customer_name": cust.name,
                "source": "public_sheet_url",
                "error": str(exc),
            })

    out: dict[int, list[str]] = {}
    for sid, custs in by_spreadsheet.items():
        try:
            conn = GoogleSheetsConnector(spreadsheet_id=sid, use_mock=False)
            all_metas = conn.list_sheets()
        except Exception as exc:
            for cust in custs:
                errors.append({
                    "customer_id": cust.id,
                    "customer_name": cust.name,
                    "source": "public_sheet_url",
                    "error": str(exc),
                })
            continue

        matched: list[tuple[Customer, str]] = []
        for cust in custs:
            raw_url = (cust.public_sheet_url or cust.sheet_url or "").strip()
            gid = _extract_gid_from_url(raw_url)
            target_meta: dict[str, Any] | None = None
            if gid is not None:
                target_meta = next((m for m in all_metas if str(m.get("sheet_id")) == str(gid)), None)
            if target_meta is None and (cust.sheet_tab_name or "").strip():
                target_norm = normalize_tab_name(cust.sheet_tab_name or "")
                target_meta = next(
                    (m for m in all_metas if not m.get("hidden") and normalize_tab_name(str(m.get("title") or "")) == target_norm),
                    None,
                )
            if target_meta is None and gid is None:
                target_meta = next((m for m in all_metas if not m.get("hidden")), None) or (all_metas[0] if all_metas else None)
            if target_meta is None:
                errors.append({
                    "customer_id": cust.id,
                    "customer_name": cust.name,
                    "source": "public_sheet_url",
                    "error": f"Không tìm thấy tab khớp trên Google Sheet (gid={gid}).",
                })
                continue
            matched.append((cust, _sheet_c4_range(str(target_meta["title"]))))

        if not matched:
            continue
        try:
            values_by_range = conn.batch_get_values(
                [rng for _, rng in matched],
                value_render_option="UNFORMATTED_VALUE",
            )
            for cust, rng in matched:
                out[cust.id] = _extract_c4_ids_from_values(values_by_range.get(rng) or [])
        except Exception as exc:
            for cust, _ in matched:
                errors.append({
                    "customer_id": cust.id,
                    "customer_name": cust.name,
                    "source": "public_sheet_url",
                    "error": str(exc),
                })
    return out


def get_customer_c4_suggestions(
    session: Session,
    customer_id: int,
    source_id: int | None = None,
) -> dict:
    """Đọc gợi ý TKQC từ cột C4:C của tab khách hàng trên Google Sheet nội bộ lẫn Sheet Team (public_sheet_url)."""
    source = _resolve_active_source(session, source_id)
    tab = None
    tabs_by_sheet: dict[Any, dict] = {}
    links_by_cid: dict[int, SheetReportCustomerLink] = {}
    errors: list[dict[str, Any]] = []
    if source is not None:
        snapshot = _latest_non_empty_snapshot(session, source.id)
        tabs_by_sheet = {
            t.get("sheet_id"): t
            for t in ((snapshot.report.get("customers") or []) if snapshot else [])
        }
        link = session.scalar(
            select(SheetReportCustomerLink).where(
                SheetReportCustomerLink.source_id == source.id,
                SheetReportCustomerLink.customer_id == customer_id,
                SheetReportCustomerLink.active.is_(True),
            )
        )
        if link:
            links_by_cid[customer_id] = link
            tab = tabs_by_sheet.get(link.sheet_id)

    source_c4 = extract_c4_act_ids_from_tab(tab)
    if links_by_cid and (tab is None or "c4_act_ids" not in tab):
        batch_src = _batch_read_source_c4_ids(source, links_by_cid, tabs_by_sheet, errors)
        source_c4 = _merge_c4_ids(source_c4, batch_src.get(customer_id, []))
    cust = session.get(Customer, customer_id)
    direct_map = _batch_read_direct_c4_ids([cust], errors) if cust is not None else {}
    c4_ids = _merge_c4_ids(source_c4, direct_map.get(customer_id, []))
    classified = _classify_c4_ids(session, customer_id, c4_ids)
    return {
        "source_id": source.id if source is not None else None,
        "c4_act_ids": c4_ids,
        "total_c4_ids_found": len(c4_ids),
        "suggested_account_ids": classified["suggested_account_ids"],
        "already_matched": classified["already_matched"],
        "conflicts": classified["conflicts"],
        "missing_in_system": classified["missing_in_system"],
        "errors": errors,
    }


def _assign_synced_account_to_customer(
    session: Session,
    acc,
    customer_id: int,
    *,
    actor: str = "sheet_c4_sync",
) -> None:
    from app.models.ad_account import ACCOUNT_ACTIVE, AdAccount, AdAccountAssignment
    from app.models.customer import utcnow
    from app.models.finance import AuditLog

    now = utcnow()
    prev_customer_id = acc.customer_id
    acc.customer_id = customer_id

    meta_id = str(acc.act_id).replace("act_", "").strip()
    ad_account = session.scalar(
        select(AdAccount).where(
            or_(
                AdAccount.meta_ad_account_id == meta_id,
                AdAccount.meta_ad_account_id == f"act_{meta_id}",
            )
        )
    )
    if ad_account is None:
        ad_account = AdAccount(
            meta_ad_account_id=f"act_{meta_id}",
            name=acc.name,
            business_manager_id=acc.bm_id,
            timezone_name=acc.timezone_name or "Asia/Ho_Chi_Minh",
            status=ACCOUNT_ACTIVE,
        )
        session.add(ad_account)
        session.flush()

    open_assignments = session.scalars(
        select(AdAccountAssignment).where(
            AdAccountAssignment.ad_account_id == ad_account.id,
            AdAccountAssignment.valid_to.is_(None),
        )
    ).all()
    for open_asg in open_assignments:
        if open_asg.customer_id != customer_id:
            open_asg.valid_to = now

    if not any(a.customer_id == customer_id for a in open_assignments):
        session.add(
            AdAccountAssignment(
                ad_account_id=ad_account.id,
                customer_id=customer_id,
                valid_from=now,
            )
        )

    session.add(
        AuditLog(
            actor=actor,
            action="customer_synced_account_auto_assigned",
            entity_type="customer",
            entity_id=str(customer_id),
            detail={"act_id": meta_id, "previous_customer_id": prev_customer_id},
        )
    )


def sync_customer_ad_accounts_from_sheets(
    session: Session,
    *,
    source_id: int | None = None,
    customer_id: int | None = None,
    force_act_ids: list[str] | None = None,
    actor: str = "sheet_c4_sync",
) -> dict:
    """Đối chiếu ID TKQC từ cột C4:C (Sheet nội bộ + Sheet Team public_sheet_url) và tự động gán TKQC chưa có chủ cho khách hàng."""
    source = _resolve_active_source(session, source_id)
    snapshot = _latest_non_empty_snapshot(session, source.id) if source is not None else None
    tabs_by_sheet = {
        t.get("sheet_id"): t
        for t in ((snapshot.report.get("customers") or []) if snapshot else [])
    }
    links_by_cid: dict[int, SheetReportCustomerLink] = {}
    if source is not None:
        links_query = select(SheetReportCustomerLink).where(
            SheetReportCustomerLink.source_id == source.id,
            SheetReportCustomerLink.active.is_(True),
        )
        if customer_id is not None:
            links_query = links_query.where(SheetReportCustomerLink.customer_id == customer_id)
        for lk in session.scalars(links_query.order_by(SheetReportCustomerLink.customer_id)).all():
            links_by_cid[lk.customer_id] = lk

    force_set = {norm for raw in (force_act_ids or []) if (norm := normalize_act_id(raw))}

    def _sync_one(target_cid: int, c4_ids: list[str]) -> dict:
        classified = _classify_c4_ids(session, target_cid, c4_ids)
        synced_by_act = classified["synced_by_act"]
        auto_assigned: list[dict] = []
        remaining_conflicts: list[dict] = []

        for item in classified["unassigned_in_db"]:
            acc = synced_by_act[item["act_id"]]
            _assign_synced_account_to_customer(session, acc, target_cid, actor=actor)
            auto_assigned.append(item)

        for item in classified["conflicts"]:
            if item["act_id"] in force_set:
                acc = synced_by_act[item["act_id"]]
                _assign_synced_account_to_customer(session, acc, target_cid, actor=actor)
                auto_assigned.append({
                    "act_id": item["act_id"],
                    "name": item["name"],
                    "status_dot": acc.status_dot,
                })
            else:
                remaining_conflicts.append(item)

        return {
            "source_id": source.id if source is not None else None,
            "customer_id": target_cid,
            "c4_ids_found": len(c4_ids),
            "auto_assigned": auto_assigned,
            "already_matched": classified["already_matched"],
            "conflicts": remaining_conflicts,
            "missing_in_system": classified["missing_in_system"],
            "suggested_account_ids": classified["suggested_account_ids"],
        }

    errors: list[dict[str, Any]] = []

    if customer_id is not None:
        cust = session.get(Customer, customer_id)
        lk = links_by_cid.get(customer_id)
        tab = tabs_by_sheet.get(lk.sheet_id) if lk else None
        source_c4 = extract_c4_act_ids_from_tab(tab)
        if lk and (tab is None or "c4_act_ids" not in tab):
            batch_src = _batch_read_source_c4_ids(source, {customer_id: lk}, tabs_by_sheet, errors)
            source_c4 = _merge_c4_ids(source_c4, batch_src.get(customer_id, []))
        direct_map = _batch_read_direct_c4_ids([cust], errors) if cust is not None else {}
        c4_ids = _merge_c4_ids(source_c4, direct_map.get(customer_id, []))
        res = _sync_one(customer_id, c4_ids)
        res["total_c4_ids_found"] = len(c4_ids)
        res["errors"] = errors
        session.flush()
        return res

    # Duyệt toàn bộ khách hàng active có link Sheet nội bộ hoặc có public_sheet_url / sheet_url
    active_customers = session.scalars(
        select(Customer).where(Customer.is_active.is_(True)).order_by(Customer.id)
    ).all()
    cust_by_id = {c.id: c for c in active_customers}
    candidate_cids = sorted(
        set(links_by_cid.keys())
        | {
            c.id
            for c in active_customers
            if (c.public_sheet_url or "").strip() or (c.sheet_url or "").strip()
        }
    )

    batch_src_map = _batch_read_source_c4_ids(source, links_by_cid, tabs_by_sheet, errors)
    direct_c4_map = _batch_read_direct_c4_ids(
        [cust_by_id[cid] for cid in candidate_cids if cid in cust_by_id],
        errors,
    )

    results: list[dict] = []
    total_c4_ids_found = 0
    total_auto_assigned = 0
    total_already_matched = 0
    total_conflicts = 0
    total_missing = 0

    for cid in candidate_cids:
        lk = links_by_cid.get(cid)
        tab = tabs_by_sheet.get(lk.sheet_id) if lk else None
        source_c4 = _merge_c4_ids(
            extract_c4_act_ids_from_tab(tab),
            batch_src_map.get(cid, []),
        )
        c4_ids = _merge_c4_ids(source_c4, direct_c4_map.get(cid, []))
        if not c4_ids:
            continue
        res = _sync_one(cid, c4_ids)
        results.append(res)
        total_c4_ids_found += len(c4_ids)
        total_auto_assigned += len(res["auto_assigned"])
        total_already_matched += len(res["already_matched"])
        total_conflicts += len(res["conflicts"])
        total_missing += len(res["missing_in_system"])

    session.flush()
    return {
        "source_id": source.id if source is not None else None,
        "total_customers_processed": len(results),
        "total_c4_ids_found": total_c4_ids_found,
        "total_auto_assigned": total_auto_assigned,
        "total_already_matched": total_already_matched,
        "total_conflicts": total_conflicts,
        "total_missing": total_missing,
        "errors": errors,
        "results": results,
    }


def _extract_gid_from_url(url: str) -> int | None:
    import re

    match = re.search(r"[#?&]gid=(\d+)", (url or "").strip())
    return int(match.group(1)) if match else None


def _resolve_direct_target_meta(
    customer: Any, gid: int | None, period: str | None, all_metas: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Chọn tab của khách trong workbook: tab đúng tháng → tab theo gid → theo tên tab → tab hiển thị đầu tiên."""
    target_meta: dict[str, Any] | None = None
    if period:
        import re as _re
        m_period = _re.match(r"^\d{4}-(\d{1,2})$", period.strip())
        if m_period:
            req_month = int(m_period.group(1))
            if 1 <= req_month <= 12:
                from app.services.teams import _extract_month_match, _pick_best_tab_for_customer

                visible_metas = [m for m in all_metas if not m.get("hidden")]
                # Nếu gid hiện tại trỏ sang tháng khác mà có tab đúng tháng yêu cầu thì ưu tiên tab đúng tháng
                gid_meta = next((m for m in all_metas if str(m.get("sheet_id")) == str(gid)), None) if gid is not None else None
                gid_match = _extract_month_match(str(gid_meta.get("title") or ""), customer.name) if gid_meta else None
                if gid_match is None or gid_match[1] != req_month:
                    best = _pick_best_tab_for_customer(visible_metas, customer.name, req_month)
                    if best is not None:
                        best_match = _extract_month_match(str(best.get("title") or ""), customer.name)
                        if best_match and best_match[1] == req_month:
                            target_meta = best
    if target_meta is None and gid is not None:
        target_meta = next(
            (m for m in all_metas if str(m.get("sheet_id")) == str(gid)),
            None,
        )
    if target_meta is None and (customer.sheet_tab_name or "").strip():
        target_norm = normalize_tab_name(customer.sheet_tab_name or "")
        target_meta = next(
            (m for m in all_metas if not m.get("hidden") and normalize_tab_name(str(m.get("title") or "")) == target_norm),
            None,
        )
    if target_meta is None and gid is None:
        target_meta = next((m for m in all_metas if not m.get("hidden")), None) or (all_metas[0] if all_metas else None)
    return target_meta


class NoMonthTabError(SheetsAPIError):
    """Workbook của khách không có tab đúng tháng cần đọc (không đoán sang tab tháng khác)."""


def _month_only_title_match(title: str, month: int, year: int | None) -> bool:
    """Tab chỉ ghi tháng, không kèm tên khách: `T12`, `T12/2026`, `T12-2026`, `Tháng 12`, `Tháng 12/2026`."""
    import re
    import unicodedata

    norm = unicodedata.normalize("NFD", str(title or "").strip().casefold())
    norm = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn").replace("đ", "d")
    m = re.match(r"^(?:t|thang)\s*0?(\d{1,2})(?:\s*[/\-.]\s*(\d{2}|\d{4}))?$", norm)
    if not m or int(m.group(1)) != month:
        return False
    if m.group(2) and year is not None:
        found = int(m.group(2))
        return (found + 2000 if found < 100 else found) == year
    return True


def _resolve_strict_month_meta(
    customer: Any, gid: int | None, period: str, all_metas: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Tab đúng tháng `period` ("YYYY-MM") trong workbook của khách, hoặc None. KHÔNG rơi về tab theo gid/tên tab/tab đầu tiên."""
    import re as _re

    m_period = _re.match(r"^(\d{4})-(\d{1,2})$", (period or "").strip())
    if not m_period or not 1 <= int(m_period.group(2)) <= 12:
        return None
    year, month = int(m_period.group(1)), int(m_period.group(2))
    from app.services.teams import _extract_month_match, _pick_best_tab_for_customer

    visible = [m for m in all_metas if not m.get("hidden")]
    best = _pick_best_tab_for_customer(visible, customer.name, month)
    if best is not None:
        matched = _extract_month_match(str(best.get("title") or ""), customer.name)
        if matched and matched[0] == 2 and matched[1] == month:
            return best
    month_only = [m for m in visible if _month_only_title_match(str(m.get("title") or ""), month, year)]
    if not month_only:
        return None
    return next((m for m in month_only if gid is not None and str(m.get("sheet_id")) == str(gid)), month_only[0])


def prefetch_direct_sheet_tabs(customers: list[Any], *, period: str | None = None, strict_month: bool = False) -> dict[str, int]:
    """Nạp trước tab của nhiều khách: gom theo spreadsheet_id, mỗi workbook tốn 1 `spreadsheets.get` metadata
    + ceil(số tab / DETAIL_PREFETCH_CHUNK) `spreadsheets.get` gộp nhiều tab, thay vì 1 request/khách.

    Phải gọi bên trong `sheets_read_batch()`: `read_customer_direct_sheet_tab` sau đó đọc từ cache của lượt.
    Mọi lỗi chỉ làm mất lợi ích nạp trước (từng khách tự đọc lẻ và nhận đúng lỗi gốc), không bao giờ ném ra.
    """
    import logging

    from app.connectors.sheets import GoogleSheetsConnector, parse_spreadsheet_url

    groups: dict[str, list[tuple[Any, int | None]]] = {}
    for customer in customers:
        raw_url = (getattr(customer, "public_sheet_url", None) or (None if strict_month else getattr(customer, "sheet_url", None)) or "").strip()
        if not raw_url:
            continue
        try:
            spreadsheet_id = parse_spreadsheet_url(raw_url)
        except ValueError:
            continue
        groups.setdefault(spreadsheet_id, []).append((customer, _extract_gid_from_url(raw_url)))
    stats = {"workbooks": len(groups), "tabs": 0}
    for spreadsheet_id, members in groups.items():
        try:
            conn = GoogleSheetsConnector(spreadsheet_id=spreadsheet_id, use_mock=False)
            all_metas = conn.list_sheets()
            titles = []
            for customer, gid in members:
                meta = (_resolve_strict_month_meta(customer, gid, period or "", all_metas) if strict_month
                        else _resolve_direct_target_meta(customer, gid, period, all_metas))
                if meta is not None and not meta.get("hidden") and meta.get("title"):
                    titles.append(str(meta["title"]))
            stats["tabs"] += conn.prefetch_sheet_details(titles)
        except Exception as exc:  # noqa: BLE001 - nạp trước chỉ là tối ưu
            logging.getLogger(__name__).warning(
                "Nạp trước tab Sheet thất bại (workbook %s…): %s", spreadsheet_id[:6], type(exc).__name__
            )
    return stats


def read_customer_direct_sheet_tab(
    customer: Customer,
    *,
    period: str | None = None,
    connector: Any | None = None,
) -> dict[str, Any]:
    """Đọc trực tiếp số liệu từ 1 tab Google Sheet của Khách/Team theo `public_sheet_url` (hoặc `sheet_url`)."""
    from app.connectors.sheets import GoogleSheetsConnector, SheetsAPIError, parse_spreadsheet_url
    from app.services.sheets_report import _build_customer_report

    raw_url = (customer.public_sheet_url or customer.sheet_url or "").strip()
    if not raw_url:
        raise ValueError("Khách hàng chưa có link Google Sheet công khai hoặc link Sheet riêng.")

    spreadsheet_id = parse_spreadsheet_url(raw_url)
    gid = _extract_gid_from_url(raw_url)
    conn = connector or GoogleSheetsConnector(spreadsheet_id=spreadsheet_id, use_mock=False)
    all_metas = conn.list_sheets()

    target_meta = _resolve_direct_target_meta(customer, gid, period, all_metas)
    if target_meta is None:
        raise SheetsAPIError(f"Không tìm thấy tab khớp trên Google Sheet (gid={gid}).")

    detail = conn.read_sheet_detail(str(target_meta["title"]))
    tab = _build_customer_report(
        target_meta,
        detail,
        linked_summary_rows=[],
        source_period=period,
    )
    resolved_gid = target_meta.get("sheet_id")
    public_url = (customer.public_sheet_url or "").strip()
    if not public_url:
        public_url = (
            f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit#gid={resolved_gid}"
            if resolved_gid is not None
            else raw_url
        )
    return {
        "tab": tab,
        "spreadsheet_id": spreadsheet_id,
        "gid": resolved_gid,
        "tab_title": target_meta.get("title"),
        "read_at": datetime.now(timezone.utc),
        "public_sheet_url": public_url,
    }


def read_customer_public_month_tab(
    customer: Customer,
    *,
    period: str,
    connector: Any | None = None,
) -> dict[str, Any]:
    """Đọc tab đúng tháng `period` từ **Sheet khách xem** (`public_sheet_url`) — nguồn duy nhất cho báo cáo gửi khách.

    Không dùng `sheet_url`/Sheet nội bộ/snapshot; không rơi về tab theo gid hay tab đầu tiên.
    Lỗi: ValueError (thiếu/sai link), NoMonthTabError (không có tab tháng đó), SheetsAPIError/SheetsAuthError (đọc lỗi).
    """
    from app.connectors.sheets import GoogleSheetsConnector, parse_spreadsheet_url
    from app.services.sheets_report import _build_customer_report

    raw_url = (customer.public_sheet_url or "").strip()
    if not raw_url:
        raise ValueError("Khách hàng chưa có link Sheet khách xem (public_sheet_url).")
    spreadsheet_id = parse_spreadsheet_url(raw_url)
    gid = _extract_gid_from_url(raw_url)
    conn = connector or GoogleSheetsConnector(spreadsheet_id=spreadsheet_id, use_mock=False)
    all_metas = conn.list_sheets()
    target_meta = _resolve_strict_month_meta(customer, gid, period, all_metas)
    if target_meta is None:
        raise NoMonthTabError(f"Sheet khách xem không có tab tháng {period[5:7]}/{period[:4]}.")
    detail = conn.read_sheet_detail(str(target_meta["title"]))
    tab = _build_customer_report(target_meta, detail, linked_summary_rows=[], source_period=period)
    return {
        "tab": tab,
        "spreadsheet_id": spreadsheet_id,
        "gid": target_meta.get("sheet_id"),
        "tab_title": target_meta.get("title"),
        "read_at": datetime.now(timezone.utc),
        "public_sheet_url": raw_url,
    }


_ORIG_READ_CUSTOMER_DIRECT_SHEET_TAB = read_customer_direct_sheet_tab
