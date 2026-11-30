"""Customer balances from explicitly linked, saved Sheets snapshots."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.ad_account import AdAccountAssignment
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportClosure, SheetReportCustomerLink, SheetReportSource, SheetReportSyncAttempt
from app.services.sheet_report_store import latest_snapshot


def customer_sheets_overview(session: Session, source: SheetReportSource) -> dict:
    snapshot = latest_snapshot(session, source.id)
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
