"""Workbook nội bộ giả: vừa là connector đọc, vừa áp dụng `spreadsheets.batchUpdate` lên lưới ô trong bộ nhớ. Không gọi mạng.

Bám theo tài liệu Sheets API: batchUpdate nguyên khối; insertRange chỉ dời cột trong vùng và dời tham chiếu công thức."""
import copy
import json
import re
from decimal import Decimal

from app.connectors.sheets import MockSheetsConnector
from app.services.customer_sheet_bill_sync import _dumps

REF = re.compile(r"(\$?)([A-Z]{1,2})(\$?)(\d+)")
CLOSED = {"sheetId", "startRowIndex", "endRowIndex", "startColumnIndex", "endColumnIndex"}


def col(name):
    return ord(name) - 65


class FakeWorkbook(MockSheetsConnector):
    def __init__(self, tabs, merges=None, hidden=(), extra_rows=20):
        super().__init__(workbook={}, merges={})
        self.titles, self.hidden, self.fail, self.batches = sorted(tabs), set(hidden), None, []
        self.before_write = None  # mô phỏng người khác sửa Sheet giữa lúc đọc và ghi
        self.grid, self.merged = {}, {}
        for title, rows in tabs.items():
            cells = {}
            for r, row in enumerate(rows, 1):
                for c, raw in enumerate(row):
                    raw = raw if isinstance(raw, dict) else {"value": raw}
                    if raw.get("value") is None and not raw.get("formula") and not raw.get("fmt"):
                        continue
                    fmt = dict(raw.get("fmt") or {})
                    if raw.get("nf"):
                        fmt["numberFormat"] = raw["nf"]
                    cells[(r, c)] = {"entered": raw.get("formula") or raw.get("value"), "fmt": fmt}
            self.grid[title] = cells
            self.merged[title] = [(m["start_row"], m["end_row"], m["start_col"], m["end_col"]) for m in (merges or {}).get(title, [])]
        self.rows = {t: len(rows) + extra_rows for t, rows in tabs.items()}

    # --- đọc ---
    def value(self, title, r, c, seen=()):
        entered = self.grid[title].get((r, c), {}).get("entered")
        if not (isinstance(entered, str) and entered.startswith("=")):
            return entered
        def num(ref):
            _, name, _, n = REF.fullmatch(ref).groups()
            v = self.value(title, int(n), col(name))
            return Decimal(str(v).replace(",", ".")) if v not in (None, "") else Decimal(0)
        if m := re.fullmatch(r"=([A-Z]+\d+)\*([A-Z]+\d+)", entered):
            return num(m[1]) * num(m[2])
        if m := re.fullmatch(r"=([A-Z]+\d+)\*(\d+)%", entered):
            return num(m[1]) * int(m[2]) / 100
        if m := re.fullmatch(r"=([A-Z]+\d+)\+([A-Z]+\d+)", entered):
            return num(m[1]) + num(m[2])
        return Decimal(0)

    def list_sheets(self):
        if self.fail:
            raise self.fail
        return [{"sheet_id": i, "title": t, "hidden": t in self.hidden} for i, t in enumerate(self.titles)]

    def read_sheet_detail(self, title):
        cells = self.grid[title]
        height, width = max(r for r, _ in cells), max(c for _, c in cells) + 1
        def meta(r, c):
            cell = cells.get((r, c), {})
            entered, fmt = cell.get("entered"), cell.get("fmt") or {}
            nf = fmt.get("numberFormat") or {}
            formula = entered if isinstance(entered, str) and entered.startswith("=") else None
            return {"formula": formula, "nf_type": nf.get("type"), "nf_pattern": nf.get("pattern"), "bg": fmt.get("backgroundColor"),
                    "note": None, "formatted": None}
        return {"title": title, "locale": "vi_VN", "grid_rows": self.rows[title], "grid_columns": width,
                "rows": [[self.value(title, r, c) for c in range(width)] for r in range(1, height + 1)],
                "cells": [[meta(r, c) for c in range(width)] for r in range(1, height + 1)],
                "merges": [dict(zip(("start_row", "end_row", "start_col", "end_col"), m)) for m in self.merged[title]]}

    # --- giao diện InternalSheetClient ---
    def read_tab(self, title, rows):
        if self.before_write:
            self.before_write()
        def cell(r, c):
            got = self.grid[title].get((r, c))
            if not got:
                return {}
            entered, out = got["entered"], {}
            if entered is not None:
                kind = "formulaValue" if isinstance(entered, str) and entered.startswith("=") else "stringValue" if isinstance(entered, str) else "numberValue"
                out["userEnteredValue"] = {kind: entered}
            if got["fmt"]:
                out["userEnteredFormat"] = copy.deepcopy(got["fmt"])
            return out
        return {"properties": {"sheetId": self.titles.index(title), "title": title, "hidden": title in self.hidden, "gridProperties": {"rowCount": self.rows[title]}},
                "merges": [dict(zip(("startRowIndex", "endRowIndex", "startColumnIndex", "endColumnIndex"), m)) for m in self.merged[title]],
                "data": [{"rowData": [{"values": [cell(r, c) for c in range(9)]} for r in range(1, rows + 1)]}]}

    def batch_update(self, requests):
        body = json.loads(_dumps({"requests": requests}), parse_float=Decimal)["requests"]
        backup = copy.deepcopy((self.grid, self.merged, self.rows))
        try:
            for request in body:
                (kind, args), = request.items()
                getattr(self, f"_{kind}")(args)
        except Exception:
            self.grid, self.merged, self.rows = backup
            raise
        self.batches.append(body)

    def _box(self, g):
        assert set(g) == CLOSED, g
        title = self.titles[g["sheetId"]]
        assert 0 <= g["startRowIndex"] < g["endRowIndex"] <= self.rows[title], "ngoài lưới"
        return title, g["startRowIndex"], g["endRowIndex"], g["startColumnIndex"], g["endColumnIndex"]

    def _cell(self, title, r, c):
        return self.grid[title].setdefault((r, c), {"entered": None, "fmt": {}})

    def _appendDimension(self, a):
        assert a["dimension"] == "ROWS"
        self.rows[self.titles[a["sheetId"]]] += a["length"]

    def _insertRange(self, a):
        assert a["shiftDimension"] == "ROWS"
        title, r0, r1, c0, c1 = self._box(a["range"])
        n = r1 - r0
        def shift(m):
            _, name, _, row = m.groups()
            return f"{m[1]}{name}{m[3]}{int(row) + n}" if int(row) > r0 and c0 <= col(name) < c1 else m[0]
        moved = {}
        for (r, c), cell in self.grid[title].items():
            if isinstance(cell["entered"], str) and cell["entered"].startswith("="):
                cell["entered"] = REF.sub(shift, cell["entered"])
            moved[(r + n if r > r0 and c0 <= c < c1 else r, c)] = cell
        self.grid[title] = moved
        out = []
        for m in self.merged[title]:
            if m[1] > r0 and m[2] < c1 and m[3] > c0:
                assert m[0] >= r0 and m[2] >= c0 and m[3] <= c1, "chèn cắt ngang vùng gộp"
                m = (m[0] + n, m[1] + n, m[2], m[3])
            out.append(m)
        self.merged[title] = out
        self.rows[title] += n

    def _copyPaste(self, a):
        title, r0, r1, c0, c1 = self._box(a["source"])
        _, d0, d1, e0, e1 = self._box(a["destination"])
        assert (r1 - r0, c1 - c0) == (1, e1 - e0) and d1 - d0 == 1
        assert not any(m[0] < r1 and m[1] > r0 and m[2] < c1 and m[3] > c0 for m in self.merged[title]), "nguồn nằm trong vùng gộp"
        for i in range(c1 - c0):
            source, target = self._cell(title, r1, c0 + i), self._cell(title, d1, e0 + i)
            if a["pasteType"] == "PASTE_FORMAT":
                target["fmt"] = copy.deepcopy(source["fmt"])
            else:
                assert a["pasteType"] == "PASTE_FORMULA"
                target["entered"] = REF.sub(lambda m: f"{m[1]}{m[2]}{m[3]}{int(m[4]) + (0 if m[3] else d1 - r1)}", source["entered"])

    def _updateCells(self, a):
        title, r0, r1, c0, c1 = self._box(a["range"])
        assert a["fields"] == "userEnteredValue" and len(a["rows"]) == r1 - r0
        for i, value in enumerate(a["rows"][0]["values"]):
            entered = next(iter((value.get("userEnteredValue") or {}).values()), None)
            self._cell(title, r1, c0 + i)["entered"] = entered

    def _repeatCell(self, a):
        assert a["fields"] == "userEnteredFormat"
        title, r0, r1, c0, c1 = self._box(a["range"])
        for r in range(r0 + 1, r1 + 1):
            for c in range(c0, c1):
                self._cell(title, r, c)["fmt"] = copy.deepcopy(a["cell"]["userEnteredFormat"])

    def _updateBorders(self, a):
        title, r0, r1, c0, c1 = self._box(a["range"])
        for r in range(r0 + 1, r1 + 1):
            for c in range(c0, c1):
                self._cell(title, r, c)["fmt"]["border"] = a["innerHorizontal"]["style"]

    def _unmergeCells(self, a):
        title, r0, r1, c0, c1 = self._box(a["range"])
        keep = []
        for m in self.merged[title]:
            if m[0] < r1 and m[1] > r0 and m[2] < c1 and m[3] > c0:
                assert m[0] >= r0 and m[1] <= r1 and m[2] >= c0 and m[3] <= c1, "gỡ gộp cắt ngang vùng gộp"
            else:
                keep.append(m)
        self.merged[title] = keep

    def _mergeCells(self, a):
        title, r0, r1, c0, c1 = self._box(a["range"])
        assert a["mergeType"] == "MERGE_ALL"
        assert not any(m[0] < r1 and m[1] > r0 and m[2] < c1 and m[3] > c0 for m in self.merged[title]), "gộp chồng vùng gộp"
        for r in range(r0 + 1, r1 + 1):
            for c in range(c0, c1):
                if (r, c) != (r0 + 1, c0) and (r, c) in self.grid[title]:
                    assert self.grid[title][(r, c)]["entered"] is None, "gộp ô làm mất dữ liệu"
        self.merged[title].append((r0, r1, c0, c1))

    # --- tiện ích cho test ---
    def line(self, title, r, columns="ABCDEFGHI"):
        return [self.grid[title].get((r, col(c)), {}).get("entered") for c in columns]
