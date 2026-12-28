"""D-133 giai đoạn 2: lập yêu cầu `spreadsheets.batchUpdate` cho MỘT tab nội bộ. Thuần tính toán, không gọi mạng.

Chỉ ghi giá trị vào A:F và I (I chỉ cho dòng USD). G:H của dòng mới lấy bằng PASTE_FORMULA từ dòng mẫu phía trên, không
hardcode % phí. Chèn bằng `insertRange` giới hạn A:I nên J:L (tiền nhận/còn) và M:P không bị dời hay sửa. Trường hợp nào
không chắc bố cục thì trả lý do để Admin làm tay, không đoán.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

from app.services.sheets_report import _norm, _source_cells
from app.services.sheets_structure import _is_separator_color

LAST_COL = 9  # A:I (chỉ số cột kết thúc, không gồm J)
_GREEN = {"backgroundColor": {"red": Decimal(0), "green": Decimal(1), "blue": Decimal(0)}}
_LINE = {"style": "SOLID", "color": {"red": Decimal(0), "green": Decimal(0), "blue": Decimal(0)}}
_REF = re.compile(r"(\$?)([A-Z]{1,3})(\$?)(\d+)")


def day_text(day: str | None) -> str:
    return "/".join(reversed(day.split("-")[1:])) if day else "?"


def is_rate_formula(formula: str | None, row: int) -> bool:
    """`=E{row}*I{row}` (hoặc đảo thứ tự)."""
    text = re.sub(r"[\s$]", "", str(formula or "")).upper()
    return text in (f"=E{row}*I{row}", f"=I{row}*E{row}")


def _own_refs(formula: str | None, row: int, columns: set[str]) -> bool:
    """Công thức chỉ tham chiếu đúng các ô cùng dòng (bỏ qua ô khóa tuyệt đối như $G$2)."""
    refs = {(c, int(n)) for a, c, b, n in _REF.findall(str(formula or "").upper()) if not (a and b)}
    return str(formula or "").startswith("=") and refs == {(c, row) for c in columns}


def update_blocker(customer: Any, internal: Any) -> str | None:
    """Lý do không được tự sửa dòng nội bộ có sẵn; None nếu sửa được."""
    n = internal.number
    if customer.is_usd != internal.is_usd:
        return "Hai Sheet ghi khác loại tiền (USD/VND) cho cùng TK, cần sửa tay."
    if internal.usd_formula:
        return f"Ô E{n} nội bộ đang là công thức, cần sửa tay."
    if internal.vnd_formula and not (customer.is_usd and is_rate_formula(internal.vnd_formula, n)):
        return f"Ô F{n} nội bộ đang là công thức khác E×I, cần sửa tay."
    if not customer.is_usd:
        return None
    if internal.rate_error:
        return f"Tỷ giá I{n} nội bộ không hợp lệ ({internal.rate_error}), cần sửa tay."
    if internal.rate is not None and internal.rate != customer.rate:
        return f"Tỷ giá I{n} nội bộ {internal.rate:f} khác Sheet khách {customer.rate:f}: không tự ghi đè, cần sửa tay."
    return amount_blocker(customer)


def amount_blocker(customer: Any) -> str | None:
    """Sheet nội bộ tính F = E×I: số VND Sheet khách phải đúng bằng tích đó, nếu không ghi xong vẫn lệch."""
    if customer.is_usd and not customer.matches_rate:
        return f"Sheet khách F{customer.number} không bằng E×I nên ghi theo công thức sẽ lệch, cần kiểm tra tay."
    return None


class TabLayout:
    def __init__(self, own: dict[str, Any], detail: dict[str, Any], rows: list[Any]) -> None:
        self.rows = rows
        self.cells = {r["row_number"]: _source_cells(r) for r in own["source_rows"]}
        self.merges = detail.get("merges") or []
        self.grid_rows = int(detail.get("grid_rows") or 0)
        offset = int(detail.get("start_row") or 0)
        self.colors = {i + offset + 1: (r[0] or {}).get("bg") for i, r in enumerate(detail.get("cells") or []) if r}
        self.blocks: list[list[Any]] = []  # [ngày, dòng đầu, dòng cuối]
        for row in rows:
            if self.blocks and self.blocks[-1][0] == row.day and self.blocks[-1][2] == row.number - 1:
                self.blocks[-1][2] = row.number
            else:
                self.blocks.append([row.day, row.number, row.number])
        for block in self.blocks:
            block[2] = max([block[2], *(m["end_row"] for m in self.merges
                                        if m["start_col"] == 0 and m["end_col"] == 1 and m["start_row"] < block[2] <= m["end_row"])])

    def _formula(self, row: int, column: str) -> str | None:
        return self.cells.get(row, {}).get(column, {}).get("formula")

    def is_separator(self, row: int) -> bool:
        if any(m["start_row"] < row <= m["end_row"] and m["start_col"] == 0 and m["end_col"] >= 8 for m in self.merges):
            return True
        cells = self.cells.get(row, {})
        blank = all(cells.get(c, {}).get("value") in (None, "") and not cells.get(c, {}).get("formula") for c in "ABCDEF")
        return blank and _is_separator_color(self.colors.get(row))

    def template(self, before: int, *, usd: bool | None = None) -> int | None:
        """Dòng tài khoản hợp lệ gần nhất phía trên `before`, có công thức phí/tổng đúng dòng."""
        for row in reversed(self.rows):
            n = row.number
            if (n < before and not row.error and (usd is None or row.is_usd == usd)
                    and _own_refs(self._formula(n, "G"), n, {"F"}) and _own_refs(self._formula(n, "H"), n, {"F", "G"})
                    and (not usd or is_rate_formula(row.vnd_formula, n))):
                return n
        return None

    def place(self, day: str) -> tuple[int, list[Any] | None]:
        """(dòng sẽ chèn, khối ngày có sẵn). ValueError khi không chắc vị trí."""
        if broken := next((r for r in self.rows if not r.day), None):
            raise ValueError(f"Sheet nội bộ có dòng {broken.number} không xác định được ngày nên chưa chèn được.")
        same = [b for b in self.blocks if b[0] == day]
        if len(same) > 1:
            raise ValueError(f"Sheet nội bộ ghi ngày {day_text(day)} ở nhiều chỗ (dòng {', '.join(str(b[1]) for b in same)}), cần thêm tay.")
        if same:
            block, at = same[0], same[0][2] + 1
        else:
            days = [b[0] for b in self.blocks]
            if days != sorted(days):
                raise ValueError("Các ngày trên Sheet nội bộ không theo thứ tự nên chưa chèn được ngày mới.")
            if not days or day < days[0]:
                raise ValueError(f"Sheet nội bộ chưa có dòng mẫu trước ngày {day_text(day)}, cần thêm tay.")
            following = next((b for b in self.blocks if b[0] > day), None)
            last = self.blocks[-1][2]
            block, at = None, following[1] if following else last + 2 if self.is_separator(last + 1) else last + 1
        if self.template(at) is None:
            raise ValueError("Không có dòng mẫu hợp lệ (công thức G:H) phía trên, cần thêm tay.")
        if any(m["end_row"] >= at and m["start_col"] < LAST_COL < m["end_col"] for m in self.merges):
            raise ValueError("Sheet nội bộ có vùng gộp ô vắt qua cột I nên không chèn an toàn được.")
        for number in (1, 2):
            for column, cell in self.cells.get(number, {}).items():
                for a, b, end in re.findall(r"\$?([A-I])\$?\d+:\$?([A-I])\$?(\d+)", str(cell.get("formula") or "").upper()):
                    if at > int(end):
                        raise ValueError(f"Công thức tổng ở {column}{number} chỉ cộng tới dòng {end}, dòng mới sẽ bị bỏ sót; cần thêm tay.")
        return at, block

    def add_blocker(self, customer: Any) -> str | None:
        try:
            self.place(customer.day)
        except ValueError as exc:
            return str(exc)
        return amount_blocker(customer)


def _grid(sheet_id: int, r0: int, r1: int, c0: int, c1: int) -> dict[str, int]:
    """Dòng 1-based, gồm cả r1; cột 0-based, không gồm c1."""
    return {"sheetId": sheet_id, "startRowIndex": r0 - 1, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}


def _number(value: Decimal) -> dict[str, Any]:
    return {"numberValue": value}


def _set(sheet_id: int, row: int, col: int, values: list[dict[str, Any]]) -> dict[str, Any]:
    return {"updateCells": {"range": _grid(sheet_id, row, row, col, col + len(values)), "fields": "userEnteredValue",
                            "rows": [{"values": [{"userEnteredValue": v} if v else {} for v in values]}]}}


def _paste(sheet_id: int, source: int, target: int, c0: int, c1: int, kind: str) -> dict[str, Any]:
    return {"copyPaste": {"source": _grid(sheet_id, source, source, c0, c1), "destination": _grid(sheet_id, target, target, c0, c1),
                          "pasteType": kind, "pasteOrientation": "NORMAL"}}


def _format(grid: dict[str, int], value: dict[str, Any]) -> dict[str, Any]:
    return {"repeatCell": {"range": grid, "cell": {"userEnteredFormat": value}, "fields": "userEnteredFormat"}}


def _borders(grid: dict[str, int]) -> dict[str, Any]:
    return {"updateBorders": {"range": grid, **{side: _LINE for side in ("top", "bottom", "left", "right", "innerHorizontal", "innerVertical")}}}


def build_requests(layout: TabLayout, sheet_id: int, adds: list[Any], updates: list[tuple[Any, Any]],
                   formats: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """`formats`: userEnteredFormat của ô A theo số dòng (đọc ngay trước khi ghi)."""
    requests: list[dict[str, Any]] = []
    for customer, internal in updates:
        if reason := update_blocker(customer, internal):
            raise ValueError(reason)
        n = internal.number
        if customer.is_usd:
            if customer.usd_raw != internal.usd_raw:
                requests.append(_set(sheet_id, n, 4, [_number(customer.usd_raw)]))
            if internal.rate is None:
                requests.append(_set(sheet_id, n, 8, [_number(customer.rate)]))
            if not internal.vnd_formula:
                value = {"formulaValue": f"=E{n}*I{n}"} if internal.vnd is None else _number(customer.vnd)
                requests.append(_set(sheet_id, n, 5, [value]))
        else:
            requests.append(_set(sheet_id, n, 5, [_number(customer.vnd)]))

    groups: dict[int, list[tuple[str, list[Any] | None, list[Any]]]] = {}
    for day in sorted({row.day for row in adds}):
        rows = [row for row in adds if row.day == day]
        if reason := next((r for r in map(layout.add_blocker, rows) if r), None):
            raise ValueError(reason)
        at, block = layout.place(day)
        groups.setdefault(at, []).append((day, block, rows))
    # Chèn từ dưới lên: các dòng phía trên (dòng mẫu, nhóm kế tiếp) giữ nguyên số dòng.
    grown = layout.grid_rows
    for at in sorted(groups, reverse=True):
        lines: list[tuple[str, list[Any] | None, Any] | None] = []  # None = dòng phân cách
        for day, block, rows in groups[at]:
            if block is None and (lines[-1] is not None if lines else not layout.is_separator(at - 1)):
                lines.append(None)
            lines += [(day, block, row) for row in rows]
            if block is None:
                lines.append(None)
        end = at + len(lines) - 1
        if end > grown:
            requests.append({"appendDimension": {"sheetId": sheet_id, "dimension": "ROWS", "length": end - grown}})
            grown = end
        requests.append({"insertRange": {"range": _grid(sheet_id, at, end, 0, LAST_COL), "shiftDimension": "ROWS"}})
        grown += len(lines)
        requests += _fill(layout, sheet_id, at, lines, formats)
        requests.append(_borders(_grid(sheet_id, at, end, 0, 8)))
    _assert_scope(requests)
    return requests


def _fill(layout: TabLayout, sheet_id: int, at: int, lines: list[Any], formats: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    fee = layout.template(at)
    anchor = next(b[1] for b in reversed(layout.blocks) if b[1] < at)
    date_format = dict(formats.get(anchor) or {})
    if (date_format.get("numberFormat") or {}).get("type") != "DATE":
        date_format["numberFormat"] = {"type": "DATE", "pattern": "d/m"}
    separators = [n for n in formats if layout.is_separator(n)]
    separator_format = formats[max((n for n in separators if n < at), default=max(separators))] if separators else _GREEN
    first_of: dict[str, int] = {}
    last_of: dict[str, int] = {}
    for offset, line in enumerate(lines):
        n = at + offset
        if line is None:
            out += [_format(_grid(sheet_id, n, n, 0, 8), separator_format),
                    {"mergeCells": {"range": _grid(sheet_id, n, n, 0, 8), "mergeType": "MERGE_ALL"}}]
            continue
        day, block, row = line
        same = layout.template(at, usd=row.is_usd)
        out.append(_paste(sheet_id, same or fee, n, 1, 9 if row.is_usd and same else 8, "PASTE_FORMAT"))
        out.append(_format(_grid(sheet_id, n, n, 0, 1), date_format))
        own_dates = block is not None and any(
            layout.cells.get(r, {}).get("A", {}).get("value") not in (None, "") for r in range(block[1] + 1, block[2] + 1))
        serial = _number(Decimal((date.fromisoformat(day) - date(1899, 12, 30)).days))
        date_value = serial if own_dates or (block is None and day not in first_of) else {}
        label = row.label or ("USD" if row.is_usd else "VND")
        out.append(_set(sheet_id, n, 0, [
            date_value, {"stringValue": label}, {"stringValue": row.act_id}, {}, _number(row.usd_raw) if row.is_usd else {},
            ({} if same else {"formulaValue": f"=E{n}*I{n}"}) if row.is_usd else _number(row.vnd)]))
        if row.is_usd:
            out.append(_set(sheet_id, n, 8, [_number(row.rate)]))
            if same:
                out.append(_paste(sheet_id, same, n, 5, 6, "PASTE_FORMULA"))
        out.append(_paste(sheet_id, fee, n, 6, 8, "PASTE_FORMULA"))
        if not own_dates:
            first_of.setdefault(day, block[1] if block else n)
            last_of[day] = n
            if block and day not in {d for d, *_ in (x for x in lines[:offset] if x)}:
                out.append({"unmergeCells": {"range": _grid(sheet_id, block[1], block[2], 0, 1)}})
    for day, first in first_of.items():
        if last_of[day] > first:
            out.append({"mergeCells": {"range": _grid(sheet_id, first, last_of[day], 0, 1), "mergeType": "MERGE_ALL"}})
    return out


def _assert_scope(requests: list[dict[str, Any]]) -> None:
    """Chốt chặn cuối: không yêu cầu nào vượt A:I; giá trị không bao giờ ghi vào G:H."""
    for request in requests:
        (kind, body), = request.items()
        if kind == "appendDimension":
            continue
        grid = body["destination"] if kind == "copyPaste" else body["range"]
        if grid["endColumnIndex"] > LAST_COL or grid["startRowIndex"] < 3:
            raise RuntimeError(f"Yêu cầu {kind} vượt phạm vi A4:I")
        if kind == "updateCells" and grid["startColumnIndex"] < 8 and grid["endColumnIndex"] > 6:
            raise RuntimeError("Không được ghi giá trị vào G:H")
