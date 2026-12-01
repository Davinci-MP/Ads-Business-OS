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


def _extract_month_match(tab_title: str, customer_name: str) -> Optional[tuple[int, int]]:
    """Kiểm tra tab có khớp tên khách hàng không.

    Trả về `(kind, month_num)` nếu khớp:
    - kind=2: Khớp kèm tháng (VD: 'JOKER T11', 'JOKER T11/2026', 'JOKER - T11', 'JOKER_T11', 'T11 JOKER', 'T11 - JOKER')
    - kind=1: Khớp trực tiếp tên khách (VD: 'JOKER')
    """
    title_norm = _normalize_text(tab_title)
    cust_norm = _normalize_text(customer_name)
    if not title_norm or not cust_norm:
        return None

    esc = re.escape(cust_norm)
    sep = r"[\s\-–|_]+"
    month_expr = r"t0?(\d{1,2})(?:/\d{2,4})?"

    # Dạng 1: {CUST} T11 / {CUST} - T11 / {CUST}_T11 / {CUST} T11/2026
    m1 = re.match(rf"^{esc}(?:{sep}|(?=\bt))?{month_expr}(?:\b|[\s\-–|_/].*)?$", title_norm)
    if m1:
        m_num = int(m1.group(1))
        if 1 <= m_num <= 12:
            return (2, m_num)

    # Dạng 2: T11 JOKER / T11 - JOKER / T11_JOKER / T11/2026 JOKER
    m2 = re.match(rf"^{month_expr}{sep}{esc}(?:\b|[\s\-–|_/].*)?$", title_norm)
    if m2:
        m_num = int(m2.group(1))
        if 1 <= m_num <= 12:
            return (2, m_num)

    # Dạng 3 (fallback): Tên tab trùng trực tiếp tên khách
    if title_norm == cust_norm:
        return (1, 0)

    return None


def _parse_customer_name_from_tab(tab_title: str) -> str:
    """Tách tên khách hàng dự kiến từ tên tab (VD: 'NIN T11' -> 'NIN', 'T11 - JACK' -> 'JACK')."""
    raw = re.sub(r"\s+", " ", (tab_title or "").strip())
    if not raw:
        return ""
    sep = r"[\s\-–|_]+"
    month_expr = r"[Tt]0?\d{1,2}(?:/\d{2,4})?"

    # Bỏ tiền tố tháng: T11 JOKER / T11 - JOKER / T11/2026 JOKER
    m_prefix = re.match(rf"^{month_expr}{sep}(.+)$", raw)
    if m_prefix:
        return m_prefix.group(1).strip(" -–|_")

    # Bỏ hậu tố tháng: NIN T11 / NIN - T11 / NIN_T11 / NIN T11/2026
    m_suffix = re.match(rf"^(.+?){sep}{month_expr}(?:[\s\-–|_/].*)?$", raw)
    if m_suffix:
        return m_suffix.group(1).strip(" -–|_")

    return raw


def _pick_best_tab_for_customer(
    visible_tabs: list[dict[str, Any]],
    customer_name: str,
    target_month: int,
) -> Optional[dict[str, Any]]:
    """Chọn tab tốt nhất cho khách: ưu tiên đúng target_month -> tháng lớn nhất -> tên khách trực tiếp."""
    best_tab: Optional[dict[str, Any]] = None
    best_score: tuple[int, int] = (-1, -1)
    for tab in visible_tabs:
        title = str(tab.get("title") or "")
        matched = _extract_month_match(title, customer_name)
        if matched is None:
            continue
        kind, m_num = matched
        if kind == 2 and m_num == target_month:
            score = (3, m_num)
        elif kind == 2:
            score = (2, m_num)
        else:
            score = (1, 0)
        if score > best_score:
            best_score = score
            best_tab = tab
    return best_tab


def parse_partner_leader_ids(raw: Any) -> list[str]:
    """Chuẩn hóa danh sách Telegram User ID hoặc @username của Leader Team đối tác."""
    import json

    items: list[str] = []
    if raw is None:
        return items
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return items
        if stripped.startswith("["):
            try:
                loaded = json.loads(stripped)
                if isinstance(loaded, list):
                    raw = loaded
            except Exception:
                raw = [s for s in stripped.split(",")]
        else:
            raw = [s for s in re.split(r"[,\n;]+", stripped)]
    if isinstance(raw, list):
        seen: set[str] = set()
        for entry in raw:
            val = str(entry or "").strip()
            if not val:
                continue
            norm = val.lower()
            if norm not in seen:
                seen.add(norm)
                items.append(val)
    return items


def serialize_partner_leader_ids(raw: Any) -> Optional[str]:
    import json

    items = parse_partner_leader_ids(raw)
    return json.dumps(items) if items else None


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
            "group_chat_id": t.group_chat_id,
            "partner_leader_ids": parse_partner_leader_ids(t.partner_leader_ids_json),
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
            "group_chat_id": team.group_chat_id,
            "partner_leader_ids": parse_partner_leader_ids(team.partner_leader_ids_json),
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
        raise ValueError("Link Google Sheet Team chưa hợp lệ hoặc chưa được cấu hình.")
    team.spreadsheet_id = spreadsheet_id

    target_month = int(month or datetime.now(VN_TZ).month)
    conn = connector or GoogleSheetsConnector(spreadsheet_id=spreadsheet_id, use_mock=False)
    tabs = conn.list_sheets()
    hidden_tabs_skipped = sum(1 for t in tabs if bool(t.get("hidden", False)))
    visible_tabs = [t for t in tabs if not bool(t.get("hidden", False)) and t.get("sheet_id") is not None]
    visible_tab_titles = [str(t.get("title") or "") for t in visible_tabs]

    all_active_customers = session.scalars(
        select(Customer)
        .where(Customer.is_active.is_(True))
        .order_by(Customer.id)
    ).all()
    team_names = {
        t.id: t.name
        for t in session.scalars(select(Team)).all()
    }

    matched_items: list[dict[str, Any]] = []
    updated_count = 0
    skipped_locked = 0
    auto_added_customers = 0
    auto_added_names: list[str] = []
    team_conflicts: list[dict[str, Any]] = []
    unmatched: list[str] = []
    matched_tab_gids: set[Any] = set()

    # 1 & 2. Khớp các tab đang hiện với khách trong Team hoặc khách chưa thuộc Team nào (team_id is None)
    for cust in all_active_customers:
        if cust.team_id not in (None, team.id):
            continue
        matched_tab = _pick_best_tab_for_customer(visible_tabs, cust.name, target_month)
        if matched_tab is None:
            if cust.team_id == team.id:
                unmatched.append(cust.name)
            continue

        gid = matched_tab["sheet_id"]
        matched_tab_gids.add(gid)
        direct_url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit#gid={gid}"

        if cust.team_id is None:
            cust.team_id = team.id
            auto_added_customers += 1
            auto_added_names.append(cust.name)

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

    # 3. Kiểm tra xung đột với khách đang thuộc Team khác (không tự ý ghi đè)
    for cust in all_active_customers:
        if cust.team_id is None or cust.team_id == team.id:
            continue
        conflict_tab = _pick_best_tab_for_customer(visible_tabs, cust.name, target_month)
        if conflict_tab is None:
            continue
        gid = conflict_tab["sheet_id"]
        matched_tab_gids.add(gid)
        team_conflicts.append({
            "customer_id": cust.id,
            "customer_name": cust.name,
            "current_team_id": cust.team_id,
            "current_team_name": team_names.get(cust.team_id, f"Team #{cust.team_id}"),
            "tab_title": conflict_tab.get("title"),
            "gid": gid,
            "url": f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit#gid={gid}",
        })

    # 4. Các tab đang hiện trên Sheet chưa có hồ sơ Customer nào trong DB
    unmatched_tabs: list[dict[str, Any]] = []
    for tab in visible_tabs:
        gid = tab.get("sheet_id")
        if gid in matched_tab_gids:
            continue
        title = str(tab.get("title") or "").strip()
        parsed_name = _parse_customer_name_from_tab(title)
        if not parsed_name:
            continue
        unmatched_tabs.append({
            "title": title,
            "parsed_name": parsed_name,
            "gid": gid,
            "url": f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit#gid={gid}",
        })

    team.last_sheet_sync_at = datetime.now(timezone.utc)
    session.flush()
    if auto_added_customers > 0:
        from app.services.staff_crm import sync_staff_telegram_scope
        sync_staff_telegram_scope(session)
        session.flush()

    return {
        "team_id": team.id,
        "spreadsheet_id": spreadsheet_id,
        "month": target_month,
        "status": "OK",
        "visible_tabs_count": len(visible_tabs),
        "hidden_tabs_skipped": hidden_tabs_skipped,
        "visible_tab_titles": visible_tab_titles,
        "auto_added_customers": auto_added_customers,
        "auto_added_names": auto_added_names,
        "team_conflicts": team_conflicts,
        "unmatched_tabs": unmatched_tabs,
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
