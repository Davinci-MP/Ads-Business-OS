"""Dịch vụ Đa Công ty / Đa Team & tự động đồng bộ Link Tab (#gid=...) cho Khách hàng từ Sheet Team."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.sheets import GoogleSheetsConnector, SheetsAPIError, SheetsAuthError, parse_spreadsheet_url
from app.models.customer import Customer
from app.models.team import StaffTeamAssignment, Team

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _normalize_text(val: str) -> str:
    return re.sub(r"\s+", " ", (val or "").strip()).casefold()


def _extract_spreadsheet_id_safe(sheet_url: Optional[str]) -> Optional[str]:
    raw = (sheet_url or "").strip()
    if not raw:
        return None
    try:
        return parse_spreadsheet_url(raw)
    except ValueError:
        return None


def _tab_matches_customer_month(tab_title: str, customer_name: str, month_num: int) -> bool:
    """Khớp tab '{Tên khách} T{Tháng}' (VD: 'LOCK T11', 'HUNTER T11')."""
    title_norm = _normalize_text(tab_title)
    cust_norm = _normalize_text(customer_name)
    if not title_norm or not cust_norm:
        return False
    pattern = rf"^{re.escape(cust_norm)}\s*[-–|]?\s*t0?{month_num}(?:\b|/.*|\s+.*)?$"
    return bool(re.match(pattern, title_norm))


def list_teams(session: Session) -> list[dict[str, Any]]:
    teams = session.scalars(select(Team).order_by(Team.id.desc())).all()
    counts = dict(
        session.execute(
            select(Customer.team_id, func.count(Customer.id))
            .where(Customer.team_id.isnot(None), Customer.is_active.is_(True))
            .group_by(Customer.team_id)
        ).all()
    )
    return [
        {
            "id": t.id,
            "name": t.name,
            "company_name": t.company_name,
            "sheet_url": t.sheet_url,
            "spreadsheet_id": t.spreadsheet_id,
            "last_sheet_sync_at": t.last_sheet_sync_at.isoformat() if t.last_sheet_sync_at else None,
            "is_active": t.is_active,
            "note": t.note,
            "customers_count": int(counts.get(t.id, 0)),
        }
        for t in teams
    ]


def get_team_detail(session: Session, team_id: int) -> dict[str, Any]:
    team = session.get(Team, team_id)
    if team is None:
        raise LookupError("Không tìm thấy Team")

    customers = session.scalars(
        select(Customer)
        .where(Customer.team_id == team.id)
        .order_by(Customer.name, Customer.id)
    ).all()
    staff_links = session.scalars(
        select(StaffTeamAssignment)
        .where(StaffTeamAssignment.team_id == team.id, StaffTeamAssignment.is_active.is_(True))
        .order_by(StaffTeamAssignment.id)
    ).all()

    return {
        "team": {
            "id": team.id,
            "name": team.name,
            "company_name": team.company_name,
            "sheet_url": team.sheet_url,
            "spreadsheet_id": team.spreadsheet_id,
            "last_sheet_sync_at": team.last_sheet_sync_at.isoformat() if team.last_sheet_sync_at else None,
            "is_active": team.is_active,
            "note": team.note,
        },
        "customers": [
            {
                "id": c.id,
                "name": c.name,
                "telegram_chat_id": c.telegram_chat_id,
                "telegram_username": c.telegram_username,
                "is_active": c.is_active,
                "public_sheet_url": c.public_sheet_url,
                "public_sheet_url_source": c.public_sheet_url_source,
                "public_sheet_url_locked": bool(c.public_sheet_url_locked),
                "sheet_url": c.sheet_url,
            }
            for c in customers
        ],
        "staff_team_assignments": [
            {
                "id": st.id,
                "staff_id": st.staff_id,
                "manage_full_team": bool(st.manage_full_team),
                "commission_basis": st.commission_basis,
                "commission_rate": str(st.commission_rate),
            }
            for st in staff_links
        ],
    }


def sync_team_sheet_links(
    session: Session,
    team_id: int,
    *,
    connector: Optional[Any] = None,
    month: Optional[int] = None,
) -> dict[str, Any]:
    """Đọc các tab đang hiện (hidden=False) trên Sheet Team khớp '{Tên khách} T{Tháng}' và gắn link #gid=... cho Customer."""
    team = session.get(Team, team_id)
    if team is None:
        raise LookupError("Không tìm thấy Team")

    spreadsheet_id = team.spreadsheet_id or _extract_spreadsheet_id_safe(team.sheet_url)
    if not spreadsheet_id:
        return {
            "team_id": team.id,
            "status": "NO_SHEET_URL",
            "matched": 0,
            "updated": 0,
            "skipped_locked": 0,
            "unmatched_customers": [],
        }
    team.spreadsheet_id = spreadsheet_id

    target_month = int(month or datetime.now(VN_TZ).month)
    conn = connector or GoogleSheetsConnector(spreadsheet_id=spreadsheet_id, use_mock=False)
    tabs = conn.list_sheets()
    visible_tabs = [t for t in tabs if not bool(t.get("hidden", False)) and t.get("sheet_id") is not None]

    customers = session.scalars(
        select(Customer)
        .where(Customer.team_id == team.id, Customer.is_active.is_(True))
        .order_by(Customer.id)
    ).all()

    matched_items: list[dict[str, Any]] = []
    updated_count = 0
    skipped_locked = 0
    unmatched: list[str] = []

    for cust in customers:
        matched_tab = next(
            (t for t in visible_tabs if _tab_matches_customer_month(str(t.get("title") or ""), cust.name, target_month)),
            None,
        )
        if matched_tab is None:
            unmatched.append(cust.name)
            continue

        gid = matched_tab["sheet_id"]
        direct_url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit#gid={gid}"
        matched_items.append({
            "customer_id": cust.id,
            "customer_name": cust.name,
            "tab_title": matched_tab.get("title"),
            "gid": gid,
            "url": direct_url,
            "locked": bool(cust.public_sheet_url_locked),
        })

        if cust.public_sheet_url_locked:
            skipped_locked += 1
            continue

        # Tự động cập nhật nếu trống hoặc link đến từ Sheet Team (hoặc chưa khóa thủ công)
        if not cust.public_sheet_url or cust.public_sheet_url_source in (None, "", "TEAM_AUTO"):
            cust.public_sheet_url = direct_url
            cust.public_sheet_url_source = "TEAM_AUTO"
            updated_count += 1
        elif cust.public_sheet_url != direct_url:
            cust.public_sheet_url = direct_url
            cust.public_sheet_url_source = "TEAM_AUTO"
            updated_count += 1

    team.last_sheet_sync_at = datetime.now(timezone.utc)
    session.flush()
    return {
        "team_id": team.id,
        "spreadsheet_id": spreadsheet_id,
        "month": target_month,
        "status": "OK",
        "visible_tabs_count": len(visible_tabs),
        "matched": len(matched_items),
        "updated": updated_count,
        "skipped_locked": skipped_locked,
        "matched_items": matched_items,
        "unmatched_customers": unmatched,
    }


def try_auto_sync_team_sheet_links(session: Session, team_id: int) -> Optional[dict[str, Any]]:
    """Đồng bộ nhẹ khi Admin lưu/cập nhật Sheet Team; không làm hỏng thao tác lưu nếu Google Sheet lỗi."""
    try:
        return sync_team_sheet_links(session, team_id)
    except (SheetsAPIError, SheetsAuthError, ValueError) as exc:
        return {"team_id": team_id, "status": "SYNC_WARNING", "error": str(exc)}
