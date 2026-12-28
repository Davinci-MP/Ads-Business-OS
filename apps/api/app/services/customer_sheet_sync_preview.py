"""D-133 (giai đoạn 1): so khớp chi tiêu ngày `Sheet khách xem → Sheet nội bộ`. CHỈ ĐỌC, không ghi Sheets, không ghi DB.

Chỉ dùng vùng A:F (Ngày, Tên TK, ID TK, Tiêu, USD, VND) từ dòng 4. Không trả về/đụng G:H (phí, tổng), J:L (USDT, NS nhận, còn)
và dòng 1–3. Ghép khách ↔ tab nội bộ bằng `SheetReportCustomerLink` (customer_id ↔ sheet_id), không ghép theo tên.
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import SheetsAPIError, parse_spreadsheet_url, sheets_read_batch
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.models.via import SyncedAdAccount
from app.services.customer_sheets import normalize_act_id, prefetch_direct_sheet_tabs, read_customer_public_month_tab
from app.services.sheets_report import _build_customer_report, _col_index, _date_value, _norm, _source_cells
from app.services.sheets_structure import _merge_anchor

logger = logging.getLogger(__name__)
VN = ZoneInfo("Asia/Ho_Chi_Minh")
ADD, CONFLICT, MATCHED, SKIPPED_ERROR = "ADD", "CONFLICT", "MATCHED", "SKIPPED_ERROR"
_STATUS_ORDER = {SKIPPED_ERROR: 0, CONFLICT: 1, ADD: 2, MATCHED: 3}
_CELL_ERROR = re.compile(r"^#(VALUE|REF|N/A|DIV/0|NAME|NUM|NULL|ERROR)", re.IGNORECASE)
_CURRENCY = re.compile(r"[A-Z]{3}")
_MAX_EXACT_INTEGER = 2 ** 53  # ID lưu dạng số lớn hơn mức này bị Google Sheets làm tròn


@dataclass
class _Row:
    number: int
    day: str | None
    act_id: str | None
    label: str
    usd: Decimal | None = None
    vnd: Decimal | None = None
    error: str | None = None
    cells: list[str] = field(default_factory=list)


def _amount(cell: dict[str, Any] | None, exponent: Decimal) -> tuple[Decimal | None, str | None]:
    """(số, lỗi). Ô trống → (None, None), không coi là 0. Chuỗi có dấu ngăn cách mơ hồ → lỗi, không đoán."""
    cell = cell or {}
    value = cell.get("value")
    formatted = str(cell.get("formatted_value") or "").strip()
    shown = formatted if _CELL_ERROR.match(formatted) else value.strip() if isinstance(value, str) else value
    if isinstance(shown, str) and _CELL_ERROR.match(shown):
        return None, f"ô báo lỗi {shown}"
    if shown in (None, ""):
        return None, "công thức chưa có kết quả" if cell.get("formula") else None
    if isinstance(shown, bool):
        return None, "giá trị không phải số tiền"
    if isinstance(shown, str):
        text = re.sub(r"(?i)vnd|vnđ|usd|[₫đ$\s]", "", shown)
        if re.fullmatch(r"-?(\d+|\d{1,3}(\.\d{3})+),\d{1,2}", text):  # "568,38": phẩy + 1–2 số chỉ có thể là phần lẻ
            text = text.replace(".", "").replace(",", ".")
        elif not re.fullmatch(r"-?\d+(\.\d{1,2})?", text):
            return None, f"“{shown[:30]}” không phải số rõ ràng"
        shown = text
    number = Decimal(str(shown))
    if not number.is_finite():
        return None, "giá trị không phải số tiền"
    return number.quantize(exponent, rounding=ROUND_HALF_UP), None


def _structure_error(tab: dict[str, Any]) -> str | None:
    header = _source_cells(next((r for r in tab.get("source_rows") or [] if r.get("row_number") == 3), {}))
    names = {column: _norm(header.get(column, {}).get("value")) for column in "ACF"}
    if names["A"] in {"ngay", "date"} and "id tk" in names["C"] and names["F"] == "vnd":
        return None
    return f"Tab “{tab.get('source_sheet')}” sai cấu trúc: dòng 3 phải có A=NGÀY, C=ID TK, F=VND."


def _difference_warning(tab: dict[str, Any]) -> str | None:
    """Khách cố ý ghi số nội bộ khác Sheet khách và theo dõi phần "Chênh" bên phải bảng. Chỉ xem tiêu đề dòng 3.

    Tab bị giới hạn đọc A:L thì không kiểm tra được: cảnh báo luôn, không mở rộng phạm vi đọc."""
    advice = "tự kiểm tra trước khi chọn"
    if tab.get("read_scope") == "A:L":
        return f"Khách có thể theo dõi Chênh O:P (tab này chỉ được đọc A:L nên chưa xác nhận được) — {advice}"
    header = _source_cells(next(r for r in tab["source_rows"] if r["row_number"] == 3))
    for column, cell in header.items():
        if _col_index(column) >= 12 and _norm(cell.get("value")).startswith("chenh"):
            where = "O:P" if column == "P" else f"cột {column}"
            return f"Khách có theo dõi Chênh {where} — {advice}"
    return None


def _row_day(number: int, rows: dict[int, dict[str, Any]], merges: list[dict[str, int]], previous: _Row | None) -> str | None:
    """Ngày của dòng: ô A (hoặc ô đầu vùng merge). A trống không merge → theo dòng tài khoản liền ngay trên; không vượt qua
    dòng phân cách và không thay thế ô ngày hỏng bằng ngày của khối trước."""
    anchor = _merge_anchor(merges, number - 1, 0)[0] + 1
    cell = rows.get(anchor, {}).get("A", {})
    if cell.get("value") not in (None, "") or cell.get("formula") or cell.get("formatted_value"):
        return _date_value(cell)
    return previous.day if anchor == number and previous is not None and previous.number == number - 1 else None


def _parse_rows(tab: dict[str, Any]) -> list[_Row]:
    """Dòng tài khoản A:F, kể cả dòng hỏng."""
    result = []
    by_number = {row["row_number"]: _source_cells(row) for row in tab["source_rows"]}
    usd_header = _norm(by_number[3].get("E", {}).get("value")) == "usd"
    merges = tab["source_analysis"].get("merges") or []
    previous: _Row | None = None
    for source in sorted([*tab["account_rows"], *tab["unclassified_rows"]], key=lambda r: r["row_number"]):
        cells = _source_cells(source)
        n = source["row_number"]
        usd, usd_error = _amount(cells.get("E"), Decimal("0.01"))
        vnd, vnd_error = _amount(cells.get("F"), Decimal("1"))
        labels = " ".join(_norm(cells.get(column, {}).get("value")) for column in "ABCD")
        if "account_id" not in source and (
            (usd is None and vnd is None and not usd_error and not vnd_error) or re.search(r"\b(tong|total|subtotal)\b", labels)
        ):
            continue  # dòng phân cách, dòng tổng hoặc dòng chỉ có dữ liệu ngoài A:F
        raw_id = cells.get("C", {}).get("value")
        rounded_id = isinstance(raw_id, (int, float, Decimal)) and abs(raw_id) > _MAX_EXACT_INTEGER
        row = _Row(n, _row_day(n, by_number, merges, previous), None if rounded_id else normalize_act_id(raw_id),
                   str(cells.get("B", {}).get("value") or "").strip(), usd, vnd)
        problems: list[tuple[str, str]] = []
        if not row.day:
            problems.append(("A", "không xác định được ngày"))
        if not row.act_id:
            problems.append(("C", "ID TK dạng số quá dài, có thể đã bị làm tròn" if rounded_id else "ID TK trống hoặc không hợp lệ"))
        if usd_error:
            problems.append(("E", usd_error))
        elif usd is not None and usd != 0 and not usd_header:
            problems.append(("E", "có số nhưng tiêu đề E3 không phải USD"))
        if vnd_error:
            problems.append(("F", vnd_error))
        elif f"F{n}" in {str(address) for address in source.get("missing_inputs") or []}:
            problems.append(("F", "công thức thiếu số đầu vào"))
        if problems:
            row.cells = [f"{column}{n}" for column, _ in problems]
            row.error = "; ".join(f"{column}{n}: {text}" for column, text in problems)
        result.append(row)
        previous = row
    return result


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _compare(customer: list[_Row], internal: list[_Row], date_from: str, date_to: str) -> tuple[list[dict[str, Any]], int]:
    """(các dòng kết quả, số dòng chỉ có bên nội bộ). Khóa so khớp trong một khách: (ngày, ID TK)."""
    in_range = lambda row: row.day is None or date_from <= row.day <= date_to  # noqa: E731
    customer, internal = [r for r in customer if in_range(r)], [r for r in internal if in_range(r)]
    groups: dict[tuple[str, str], tuple[list[_Row], list[_Row]]] = defaultdict(lambda: ([], []))
    items: list[dict[str, Any]] = []
    unresolved: list[_Row] = []  # dòng nội bộ hỏng ngày/ID: có thể chính là dòng đang tìm

    def emit(status: str, c: _Row | None, i: _Row | None, message: str | None = None, cells: list[str] | None = None) -> None:
        base = c or i
        both_vnd = c is not None and i is not None and c.vnd is not None and i.vnd is not None
        items.append({
            "date": base.day, "ad_account_id": base.act_id, "account_name": base.label or None, "status": status,
            "customer_usd": _text(c.usd) if c else None, "customer_vnd": _text(c.vnd) if c else None,
            "internal_usd": _text(i.usd) if i else None, "internal_vnd": _text(i.vnd) if i else None,
            "diff_vnd": _text(c.vnd - i.vnd) if both_vnd else None,
            "default_selected": status == ADD, "message": message, "cells": cells or [],
            "customer_row": c.number if c else None, "internal_row": i.number if i else None,
        })

    for side, rows in ((0, customer), (1, internal)):
        for row in rows:
            if row.day and row.act_id:
                groups[(row.day, row.act_id)][side].append(row)
                continue
            where = "Sheet nội bộ" if side else "Sheet khách"
            emit(SKIPPED_ERROR, None if side else row, row if side else None, f"{where} — {row.error}", [f"{where} {c}" for c in row.cells])
            if side:
                unresolved.append(row)

    internal_only = 0
    for (day, act_id), (left, right) in sorted(groups.items()):
        if not left:
            internal_only += 1
            continue
        c, i = left[0], right[0] if right else None
        problems, cells = [], []
        for where, rows in (("Sheet khách", left), ("Sheet nội bộ", right)):
            if len(rows) > 1:
                problems.append(f"{where} — trùng ngày và ID TK ở các dòng {', '.join(str(r.number) for r in rows)}")
                cells += [f"{where} C{r.number}" for r in rows]
            for row in rows:
                if row.error:
                    problems.append(f"{where} — {row.error}")
                    cells += [f"{where} {address}" for address in row.cells]
        if not problems and c.vnd is None:
            problems.append(f"Sheet khách — F{c.number}: chưa nhập số VND")
            cells.append(f"Sheet khách F{c.number}")
        blockers = [] if i else [r for r in unresolved if r.day in (None, day) and r.act_id in (None, act_id)]
        if not problems and blockers:
            rows_text = ", ".join(str(r.number) for r in blockers)
            problems.append(f"Chưa kết luận được là dòng mới: Sheet nội bộ có dòng hỏng ngày/ID TK (dòng {rows_text})")
        if problems:
            emit(SKIPPED_ERROR, c, i, "; ".join(problems), cells)
        elif i is None:
            emit(ADD, c, None)
        elif c.vnd == i.vnd and (c.usd or 0) == (i.usd or 0):  # USD trống ở TK VND tương đương 0
            emit(MATCHED, c, i)
        else:
            emit(CONFLICT, c, i, "Dòng nội bộ có sẵn nhưng ô VND trống." if i.vnd is None else None)
    return items, internal_only


def preview_customer_sheet_sync(
    session: Session, source: SheetReportSource, *, date_from: date | None = None, date_to: date | None = None,
    customer_ids: list[int] | None = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Xem trước đồng bộ. ValueError khi khoảng ngày sai; SheetsAPIError khi không mở được Sheet nội bộ."""
    from app.connectors.sheets import GoogleSheetsConnector

    yesterday = (now or datetime.now(VN)).astimezone(VN).date() - timedelta(days=1)
    start = date_from or date_to or yesterday
    end = date_to or start
    if start > end:
        raise ValueError("Từ ngày phải trước hoặc bằng đến ngày.")
    if {start.strftime("%Y-%m"), end.strftime("%Y-%m")} != {source.period}:
        raise ValueError(f"Khoảng ngày phải nằm trong kỳ {source.period} của nguồn đang chọn.")

    query = (
        select(SheetReportCustomerLink, Customer).join(Customer, Customer.id == SheetReportCustomerLink.customer_id)
        .where(SheetReportCustomerLink.source_id == source.id, SheetReportCustomerLink.active.is_(True),
               Customer.is_active.is_(True), Customer.daily_report_paused.is_(False))
        .order_by(Customer.name, Customer.id)
    )
    if customer_ids is not None:
        query = query.where(Customer.id.in_(customer_ids))
    linked = [(link, customer) for link, customer in session.execute(query)]
    items: list[dict[str, Any]] = []
    internal_only = 0

    with sheets_read_batch():
        metas: dict[int, dict[str, Any]] = {}
        if linked:
            internal = GoogleSheetsConnector(spreadsheet_id=parse_spreadsheet_url(source.spreadsheet_id), use_mock=False)
            metas = {int(meta["sheet_id"]): meta for meta in internal.list_sheets() if meta.get("sheet_id") is not None}
            internal.prefetch_sheet_details([
                str(metas[link.sheet_id]["title"]) for link, _ in linked
                if link.sheet_id in metas and not metas[link.sheet_id].get("hidden")
            ])
            prefetch_direct_sheet_tabs([customer for _, customer in linked], period=source.period, strict_month=True)
        for link, customer in linked:
            meta = metas.get(link.sheet_id)
            title = str(meta["title"]) if meta else link.source_title
            try:
                if meta is None:
                    raise ValueError(f"Sheet nội bộ không còn tab “{title}” đã liên kết.")
                if meta.get("hidden"):
                    raise ValueError(f"Tab nội bộ “{title}” đang bị ẩn nên không đọc.")
                public = read_customer_public_month_tab(customer, period=source.period)["tab"]
                own = _build_customer_report(meta, internal.read_sheet_detail(title), linked_summary_rows=[], source_period=source.period)
                for tab, where in ((public, "Sheet khách"), (own, "Sheet nội bộ")):
                    if error := _structure_error(tab):
                        raise ValueError(f"{where} — {error}")
                rows, only = _compare(_parse_rows(public), _parse_rows(own), start.isoformat(), end.isoformat())
                internal_only += only
                if warning := _difference_warning(own):
                    for row in rows:
                        if row["status"] in (ADD, CONFLICT):
                            row.update(warning=warning, default_selected=False)
            except Exception as exc:  # noqa: BLE001 - lỗi một khách không làm hỏng cả lượt
                known = isinstance(exc, (ValueError, SheetsAPIError)) and str(exc)
                if not known:
                    logger.warning("Xem trước đồng bộ Sheet lỗi (khách %s): %s", customer.id, type(exc).__name__)
                rows = [{
                    "date": None, "ad_account_id": None, "account_name": None, "status": SKIPPED_ERROR,
                    "customer_usd": None, "customer_vnd": None, "internal_usd": None, "internal_vnd": None, "diff_vnd": None,
                    "default_selected": False, "message": str(exc) if known else "Không đọc được dữ liệu của khách này.",
                    "cells": [], "customer_row": None, "internal_row": None,
                }]
            rows.sort(key=lambda r: (_STATUS_ORDER[r["status"]], r["date"] or "", r["customer_row"] or r["internal_row"] or 0))
            items += [{"customer_id": customer.id, "name": customer.name, "internal_tab_title": title, "warning": None, **row} for row in rows]

    # Cột B trên Sheet thường chỉ ghi loại tiền: lấy tên TKQC đã đồng bộ nếu có.
    act_ids = {item["ad_account_id"] for item in items if item["ad_account_id"]}
    names = dict(session.execute(
        select(SyncedAdAccount.act_id, SyncedAdAccount.name).where(SyncedAdAccount.act_id.in_(act_ids))
    ).all()) if act_ids else {}
    for item in items:
        label = item["account_name"]
        item["currency"] = label.upper() if label and _CURRENCY.fullmatch(label.upper()) else None
        item["account_name"] = names.get(item["ad_account_id"]) or (None if item["currency"] else label)

    def count(status: str) -> int:
        return sum(item["status"] == status for item in items)

    return {
        "dry_run": True, "source_id": source.id, "period": source.period,
        "date_from": start.isoformat(), "date_to": end.isoformat(),
        "summary": {
            "customers_checked": len(linked), "add": count(ADD), "conflict": count(CONFLICT),
            "matched": count(MATCHED), "skipped_error": count(SKIPPED_ERROR), "internal_only": internal_only,
        },
        "items": items,
    }
