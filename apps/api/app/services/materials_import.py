"""D-113: đọc Google Sheet `Nguyên Liệu ` → xem trước → xác nhận import (idempotent). CHỈ ĐỌC Google Sheets.

Parser nhận cột theo TIÊU ĐỀ (không cố định vị trí) vì cấu trúc `BÁN T11` / `BÁN T12` khác nhau: đơn giá được bóc từ
tiêu đề cột số lượng (`VIA 7$`, `PAGE 5$`, `TKQC 10$`). Tab/cột không nhận diện được sẽ được báo rõ, không đoán.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import GoogleSheetsConnector, parse_spreadsheet_url
from app.models.customer import Customer
from app.models.materials import (
    MaterialAdAccountAssignment, MaterialBuyer, MaterialFundEntry, MaterialPurchase, MaterialSale, MaterialVia,
)
from app.services import materials as svc

DEFAULT_SPREADSHEET_ID = "1xWsS7WO-D899MKrC5z-zwBQMF5s0wwPyugunwgARJYU"
HEADER_SCAN_ROWS = 15
SAMPLE_LIMIT = 8

# field -> (exact, words). Thứ tự khai báo = thứ tự ưu tiên chiếm cột.
VIA_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "email_password": (("pass", "pass mail", "mk mail", "mat khau mail", "hotmail pass", "pass hotmail", "mk hotmail", "mk email", "pass email", "email password"),
                       ("pass mail", "mk mail", "pass hotmail", "mk hotmail", "hotmail pass")),
    "backup_email": (("mail khoi phuc", "email khoi phuc", "mail kp", "email du phong", "mail du phong", "backup email", "backup"),
                     ("khoi phuc", "du phong", "backup")),
    "email": (("email", "mail", "hotmail"), ("email", "hotmail", "mail")),
    "fb_password": (("mk", "password", "mat khau", "mk fb", "pass fb", "mk via", "pass via"), ("mk", "password", "mat khau")),
    "two_fa": (("2fa", "two fa", "twofa", "ma 2fa", "key 2fa"), ("2fa", "twofa")),
    "cookie": (("cookie", "cookies"), ("cookie", "cookies")),
    "token": (("token", "eaab", "eaag"), ("token",)),
    "fb_uid": (("uid", "id via", "fb uid", "uid via", "id fb", "id facebook", "id"), ("uid", "id via")),
    "status": (("trang thai", "status", "live die", "tinh trang"), ("trang thai", "status")),
    "customer": (("khach", "khach hang", "job ban", "job", "nguoi mua", "ten khach", "khach mua"), ("khach", "job", "nguoi mua")),
    "note": (("ghi chu", "note"), ("ghi chu", "note")),
}
TKQC_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "ad_account": (("id tkqc", "id tk", "tkqc", "id tai khoan", "ad account", "account id", "act id", "act"), ("id tkqc", "id tk", "tkqc", "act")),
    "via_uid": (("id via", "uid via", "via", "uid", "fb uid"), ("id via", "uid via", "uid")),
    "account_name": (("ten tk", "ten tkqc", "ten tai khoan", "name"), ("ten tk", "ten tai khoan")),
    "date": (("ngay", "ngay cap", "date"), ("ngay",)),
    "customer": (("khach", "khach hang", "job ban", "job", "nguoi mua", "ten khach"), ("khach", "job", "nguoi mua")),
    "status": (("trang thai", "status", "live die", "tinh trang"), ("trang thai", "status")),
    "flag": (("v", "flag", "danh dau"), ()),
}
SALE_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "date": (("ngay", "date", "ngay ban"), ("ngay",)),
    "buyer": (("job ban", "job", "khach", "khach hang", "nguoi mua", "ten khach"), ("job", "khach", "nguoi mua")),
    "payment": (("thanh toan", "tt", "trang thai", "trang thai tt", "tinh trang"), ("thanh toan", "trang thai")),
    "note": (("ghi chu", "note"), ("ghi chu", "note")),
}
PRICED_QTY = re.compile(r"^(via|tkqc|tk|page|fanpage|bm)\s*(\d+(?:[.,]\d+)?)\s*\$?$")
ITEM_OF = {"via": "VIA", "tkqc": "TKQC", "tk": "TKQC", "page": "PAGE", "fanpage": "PAGE", "bm": "OTHER"}
PAID_WORDS = {"done", "da tt", "da thanh toan", "paid", "x", "ok", "xong", "hoan thanh", "da thu"}


def norm(value: Any) -> str:
    text = unicodedata.normalize("NFD", str(value or "").strip().casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).replace("đ", "d")
    return re.sub(r"\s+", " ", re.sub(r"[^\w$ ./]", " ", text)).strip()


def map_columns(header: list[Any], fields: dict[str, tuple[tuple[str, ...], tuple[str, ...]]]) -> dict[str, int]:
    cells = [norm(c) for c in header]
    used: set[int] = set()
    found: dict[str, int] = {}
    for field, (exact, words) in fields.items():
        idx = next((i for i, c in enumerate(cells) if i not in used and c in exact), None)
        if idx is None:
            idx = next((i for i, c in enumerate(cells) if i not in used and c and any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", c) for w in words)), None)
        if idx is not None:
            found[field] = idx
            used.add(idx)
    return found


def find_header(rows: list[list[Any]], fields: dict, required: str) -> Optional[tuple[int, dict[str, int]]]:
    for r_idx, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        mapping = map_columns(row, fields)
        if required in mapping:
            return r_idx, mapping
    return None


def cell(row: list[Any], idx: Optional[int]) -> str:
    return str(row[idx]).strip() if idx is not None and idx < len(row) and row[idx] is not None else ""


def parse_date(text: str, default_year: int) -> Optional[date]:
    raw = text.strip()
    if not raw:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", raw):
            y, m, d = (int(x) for x in raw.split("-"))
            return date(y, m, d)
        match = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?", raw)
        if match:
            d, m, y = int(match.group(1)), int(match.group(2)), match.group(3)
            year = default_year if not y else (int(y) + 2000 if len(y) == 2 else int(y))
            return date(year, m, d)
        if re.fullmatch(r"\d{5}(\.\d+)?", raw) and 30000 < float(raw) < 80000:  # số serial Google Sheets (chỉ để nhận diện ngày)
            return date(1899, 12, 30) + timedelta(days=int(float(raw)))
    except ValueError:
        return None
    return None


def parse_int(text: str) -> Optional[int]:
    raw = text.replace(" ", "")
    if not re.fullmatch(r"\d{1,6}", raw):
        return None
    return int(raw) or None


def parse_vnd(text: str) -> Optional[Decimal]:
    """`120.000 đ` -> 120000 (VNĐ không có phần lẻ; dấu chấm là phân cách nghìn)."""
    raw = re.sub(r"[^\d-]", "", text or "")
    return Decimal(raw) if re.fullmatch(r"-?\d+", raw) else None


def parse_usd(text: str) -> Optional[Decimal]:
    """`$1.234,50` / `$20,00` / `$14` -> Decimal (dấu chấm = nghìn, dấu phẩy = thập phân kiểu Việt Nam)."""
    raw = (text or "").replace("$", "").replace(" ", "")
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})*(,\d+)?", raw) or re.fullmatch(r"-?\d+(,\d+)?", raw):
        try:
            return Decimal(raw.replace(".", "").replace(",", "."))
        except InvalidOperation:
            return None
    return None


def tab_kind(title: str) -> str:
    key = norm(title)
    if key == "info via":
        return "VIA"
    if key == "info tkqc":
        return "TKQC"
    if re.match(r"^ban t\d", key):
        return "SALES"
    return "IGNORED"


def tab_year(title: str, default_year: int) -> int:
    match = re.search(r"/(\d{4})", title)
    return int(match.group(1)) if match else default_year


def status_of(text: str) -> str:
    return "DIE" if re.search(r"\b(die|dead|chet|khoa)\b", norm(text)) else "LIVE"


def digest(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:40]


def build_connector(spreadsheet_id: str) -> GoogleSheetsConnector:
    return GoogleSheetsConnector(spreadsheet_id=spreadsheet_id, use_mock=False)


def resolve_spreadsheet_id(value: Optional[str]) -> str:
    if not (value or "").strip():
        return DEFAULT_SPREADSHEET_ID
    try:
        return parse_spreadsheet_url(value or "")
    except ValueError as exc:
        raise svc.MaterialsError(str(exc)) from None


def parse_workbook(connector: Any, default_year: int) -> dict[str, Any]:
    """Đọc mọi tab → dữ liệu chuẩn hóa + tóm tắt từng tab. Không ghi DB."""
    result: dict[str, Any] = {"tabs": [], "vias": [], "assignments": [], "sales": [], "purchases": [], "funds": []}
    for sheet in connector.list_sheets():
        title = sheet["title"]
        kind = tab_kind(title)
        summary = {"title": title, "kind": kind, "status": "IGNORED", "columns": {}, "valid_rows": 0, "skipped_rows": 0, "skipped_samples": []}
        result["tabs"].append(summary)
        if kind == "IGNORED":
            summary["message"] = "Tab không thuộc phạm vi import (INFO VIA, INFO TKQC, BÁN T*)."
            continue
        if sheet.get("hidden"):
            summary["status"] = "HIDDEN"
            summary["message"] = ("Tab đang ẩn nên hệ thống không đọc (quy tắc bảo vệ tab ẩn). Bỏ ẩn tab trong Google Sheets rồi "
                                  "bấm Xem trước lại nếu muốn import tab này.")
            continue
        rows = connector.read_grid(title).get("rows") or []
        {"VIA": _parse_vias, "TKQC": _parse_assignments, "SALES": _parse_sales}[kind](rows, title, summary, result, tab_year(title, default_year))
    result["names"] = collect_names(result)
    return result


def _skip(summary: dict[str, Any], row_no: int, reason: str) -> None:
    summary["skipped_rows"] += 1
    if len(summary["skipped_samples"]) < SAMPLE_LIMIT:
        summary["skipped_samples"].append({"row": row_no, "reason": reason})


def _header_or_fail(rows, fields, required, summary, label):
    found = find_header(rows, fields, required)
    if found is None:
        summary["status"] = "UNRECOGNIZED"
        summary["message"] = f"Không thấy dòng tiêu đề có cột {label} trong {HEADER_SCAN_ROWS} dòng đầu; tab này chưa được import."
        return None
    header_idx, mapping = found
    summary["status"] = "OK"
    summary["columns"] = {field: str(rows[header_idx][i]).strip() for field, i in mapping.items()}
    return header_idx, mapping


def _parse_vias(rows, title, summary, result, year):
    found = _header_or_fail(rows, VIA_FIELDS, "fb_uid", summary, "UID/ID VIA")
    if not found:
        return
    header_idx, m = found
    seen: set[str] = set()
    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        uid = re.sub(r"\D", "", cell(row, m["fb_uid"]))
        if not uid:
            if any(str(c).strip() for c in row):
                _skip(summary, offset, "thiếu UID")
            continue
        if uid in seen:
            _skip(summary, offset, f"UID {uid} trùng trong tab")
            continue
        seen.add(uid)
        summary["valid_rows"] += 1
        mail = cell(row, m.get("email"))
        if mail and "@" not in mail:  # cột email chỉ nhận địa chỉ thật, không bao giờ nhận mật khẩu
            summary["invalid_email_rows"] = summary.get("invalid_email_rows", 0) + 1
            mail = ""
        result["vias"].append({
            "fb_uid": uid, "row": offset, "status": status_of(cell(row, m.get("status"))), "customer_name": cell(row, m.get("customer")),
            "fb_password": cell(row, m.get("fb_password")), "two_fa": cell(row, m.get("two_fa")), "email": mail,
            "email_password": cell(row, m.get("email_password")), "backup_email": cell(row, m.get("backup_email")),
            "cookie": cell(row, m.get("cookie")), "token": cell(row, m.get("token")), "note": cell(row, m.get("note"))})


def _parse_assignments(rows, title, summary, result, year):
    found = _header_or_fail(rows, TKQC_FIELDS, "ad_account", summary, "ID TKQC")
    if not found:
        return
    header_idx, m = found
    if "flag" not in m and "status" in m and m["status"] + 1 < max(len(r) for r in rows[:HEADER_SCAN_ROWS] or [[]]):
        if not cell(rows[header_idx], m["status"] + 1):  # cột đánh dấu `v` ngay sau TÌNH TRẠNG không có tiêu đề
            m["flag"] = m["status"] + 1
    occurrences: dict[str, int] = {}
    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        acct = svc.normalize_act_id(re.sub(r"\s", "", cell(row, m["ad_account"])))
        if not acct:
            if any(str(c).strip() for c in row):
                _skip(summary, offset, "thiếu ID TKQC")
            continue
        if not acct.isdigit():
            _skip(summary, offset, f"ID TKQC không phải số: {acct[:20]}")
            continue
        via_uid = re.sub(r"\D", "", cell(row, m.get("via_uid")))
        day = parse_date(cell(row, m.get("date")), year)
        base = digest(title, via_uid, acct, day)
        occurrences[base] = occurrences.get(base, 0) + 1
        summary["valid_rows"] += 1
        result["assignments"].append({
            "source_key": digest(base, occurrences[base]), "assigned_date": day, "via_fb_uid": via_uid or None, "ad_account_id": acct,
            "account_name": cell(row, m.get("account_name")) or None, "customer_name": cell(row, m.get("customer")),
            "status": status_of(cell(row, m.get("status"))), "flag_note": cell(row, m.get("flag")) or None, "row": offset})


def _find(cells: list[str], names: tuple[str, ...], start: int = 0, stop: Optional[int] = None) -> Optional[int]:
    return next((i for i in range(start, len(cells) if stop is None else stop) if cells[i] in names), None)


def _row_blank(row: list[Any], cols: list[Optional[int]]) -> bool:
    return not any(cell(row, c) for c in cols if c is not None)


def _parse_sales(rows, title, summary, result, year):
    """Tab BÁN T*: 3 khối cạnh nhau — BÁN HÀNG (NGÀY, <loại> <giá>$..., THÀNH TIỀN, <khách>, TÌNH TRẠNG),
    NHẬP HÀNG (NGÀY NHẬP, LOẠI HÀNG, ĐƠN GIÁ, SỐ LƯỢNG, ...) và NGÂN SÁCH (NGÀY, SỐ TIỀN, TÌNH TRẠNG)."""
    header_idx = next((r for r, row in enumerate(rows[:HEADER_SCAN_ROWS]) if any(PRICED_QTY.match(norm(h)) for h in row)), None)
    if header_idx is None:
        summary["status"] = "UNRECOGNIZED"
        summary["message"] = "Không thấy dòng tiêu đề có cột số lượng kèm đơn giá (vd `VIA 7$`); tab này chưa được import."
        return
    cells = [norm(h) for h in rows[header_idx]]
    purchase_start = _find(cells, ("ngay nhap",))
    sale_end = purchase_start if purchase_start is not None else len(cells)
    qty_cols = {i: (ITEM_OF[m.group(1)], Decimal(m.group(2).replace(",", "."))) for i, c in enumerate(cells[:sale_end]) if (m := PRICED_QTY.match(c))}
    date_col = _find(cells, ("ngay", "date", "ngay ban"), 0, sale_end)
    total_col = _find(cells, ("thanh tien",), 0, sale_end)
    buyer_col = next((i for i, c in enumerate(cells[:sale_end]) if c in SALE_FIELDS["buyer"][0]), None)
    if buyer_col is None and total_col is not None and total_col + 1 < sale_end and cells[total_col + 1] not in ("tinh trang", "tong"):
        buyer_col = total_col + 1  # tiêu đề cột khách là tên một khách (vd "Tommy"); cột nằm ngay sau THÀNH TIỀN
    pay_col = _find(cells, ("tinh trang", "thanh toan", "trang thai"), (buyer_col or 0) + 1, sale_end)
    if buyer_col is None or date_col is None or not qty_cols:
        summary["status"] = "UNRECOGNIZED"
        summary["message"] = "Không xác định được cột NGÀY / cột khách (ngay sau THÀNH TIỀN) / cột số lượng; tab này chưa được import."
        return
    summary["status"] = "OK"
    header = rows[header_idx]
    summary["columns"] = {"date": str(header[date_col]).strip(), "buyer": f"cột {buyer_col + 1} (sau THÀNH TIỀN)",
                          "payment": str(header[pay_col]).strip() if pay_col is not None else "—",
                          **{f"qty:{str(header[i]).strip()}": f"{t} × {p}$" for i, (t, p) in qty_cols.items()},
                          "blocks": "bán" + (" · nhập hàng" if purchase_start is not None else "")}
    summary["blocks"] = {"sales": 0, "purchases": 0, "funds": 0}
    summary["price_overrides"] = 0
    occurrences: dict[str, int] = {}
    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if _row_blank(row, [date_col, buyer_col, *qty_cols]):
            continue
        buyer = cell(row, buyer_col)
        if norm(buyer).startswith("tong"):
            continue
        if not buyer:
            _skip(summary, offset, "thiếu tên khách")
            continue
        day = parse_date(cell(row, date_col), year)
        if day is None:
            _skip(summary, offset, "thiếu hoặc sai định dạng ngày")
            continue
        lines = [(t, p, q) for i, (t, p) in qty_cols.items() if (q := parse_int(cell(row, i)))]
        if not lines:
            _skip(summary, offset, "không có số lượng hợp lệ")
            continue
        sheet_total = parse_usd(cell(row, total_col)) if total_col is not None else None
        header_total = sum((p * q for _, p, q in lines), Decimal(0))
        if sheet_total is not None and sheet_total != header_total:
            if len(lines) == 1 and (sheet_total / lines[0][2]).quantize(Decimal("0.0001")) * lines[0][2] == sheet_total:
                item, _, qty = lines[0]  # đơn giá thực tế của dòng khác tiêu đề cột: lấy theo THÀNH TIỀN trong Sheet
                lines = [(item, (sheet_total / qty).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), qty)]
                summary["price_overrides"] += 1
            else:
                summary.setdefault("warnings", []).append(f"dòng {offset}: THÀNH TIỀN {sheet_total} ≠ {header_total} theo tiêu đề; đã dùng đơn giá tiêu đề")
        paid = norm(cell(row, pay_col)) in PAID_WORDS
        for item, price, qty in lines:
            base = digest(title, day, norm(buyer), item, qty, price, paid)
            occurrences[base] = occurrences.get(base, 0) + 1
            summary["valid_rows"] += 1
            summary["blocks"]["sales"] += 1
            result["sales"].append({"source_key": digest(base, occurrences[base]), "sale_date": day, "buyer_name": buyer, "item_type": item,
                                    "quantity": qty, "unit_price_usd": price, "payment_status": "PAID" if paid else "UNPAID",
                                    "note": None, "row": offset, "tab": title})
    if purchase_start is not None:
        _parse_purchases(rows, title, summary, result, year, header_idx, cells, purchase_start)
    _parse_funds(rows, title, summary, result, year)


def _parse_purchases(rows, title, summary, result, year, header_idx, cells, start):
    cat = _find(cells, ("loai hang",), start)
    price_col = _find(cells, ("don gia",), start)
    qty_col = _find(cells, ("so luong",), start)
    status_col = _find(cells, ("tinh trang",), start)
    if cat is None or price_col is None or qty_col is None:
        summary["message"] = "Khối NHẬP HÀNG thiếu cột LOẠI HÀNG / ĐƠN GIÁ / SỐ LƯỢNG: chưa import phần nhập hàng."
        return
    occurrences: dict[str, int] = {}
    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if _row_blank(row, [start, cat, price_col, qty_col]):
            continue
        day, category, price, qty = parse_date(cell(row, start), year), cell(row, cat), parse_vnd(cell(row, price_col)), parse_int(cell(row, qty_col))
        if day is None or not category or price is None or price <= 0 or not qty:
            _skip(summary, offset, "khối nhập hàng thiếu ngày/loại hàng/đơn giá/số lượng")
            continue
        paid = norm(cell(row, status_col)) in PAID_WORDS
        base = digest(title, "buy", day, norm(category), price, qty, paid)
        occurrences[base] = occurrences.get(base, 0) + 1
        summary["valid_rows"] += 1
        summary["blocks"]["purchases"] += 1
        result["purchases"].append({"source_key": digest(base, occurrences[base]), "purchase_date": day, "item_category": category,
                                    "unit_price_vnd": price, "quantity": qty, "payment_status": "PAID" if paid else "UNPAID", "row": offset})


def _parse_funds(rows, title, summary, result, year):
    """Khối NGÂN SÁCH: dòng tiêu đề riêng (NGÀY | SỐ TIỀN | TÌNH TRẠNG) nằm trong cùng tab, thường ở dòng dữ liệu đầu tiên."""
    for r_idx, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        cells = [norm(c) for c in row]
        col = _find(cells, ("so tien",))
        if col is not None and col >= 1 and cells[col - 1] == "ngay":
            break
    else:
        return
    status_col = col + 1 if col + 1 < len(cells) and cells[col + 1] == "tinh trang" else None
    occurrences: dict[str, int] = {}
    for offset, row in enumerate(rows[r_idx + 1:], start=r_idx + 2):
        if _row_blank(row, [col - 1, col]):
            continue
        day, amount = parse_date(cell(row, col - 1), year), parse_vnd(cell(row, col))
        if day is None or amount is None or amount <= 0:
            _skip(summary, offset, "khối ngân sách thiếu ngày hoặc số tiền (có thể là dòng tổng)")
            continue
        status = "DONE" if norm(cell(row, status_col)) in PAID_WORDS else "PENDING"
        base = digest(title, "fund", day, amount, status)
        occurrences[base] = occurrences.get(base, 0) + 1
        summary["valid_rows"] += 1
        summary["blocks"]["funds"] += 1
        result["funds"].append({"source_key": digest(base, occurrences[base]), "entry_date": day, "amount_vnd": amount, "status": status, "row": offset})


def collect_names(parsed: dict[str, Any]) -> dict[str, dict[str, Any]]:
    names: dict[str, dict[str, Any]] = {}
    for bucket, field in (("vias", "customer_name"), ("assignments", "customer_name"), ("sales", "buyer_name")):
        for item in parsed[bucket]:
            raw = re.sub(r"\s+", " ", item.get(field) or "").strip()
            if raw:
                slot = names.setdefault(svc.name_key(raw), {"name": raw, "count": 0})
                slot["count"] += 1
    return names


def suggest_mappings(db: Session, names: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    customers: dict[str, list[Customer]] = {}
    for c in db.scalars(select(Customer)):
        customers.setdefault(svc.name_key(c.name), []).append(c)
    buyers = {b.name_key: b for b in db.scalars(select(MaterialBuyer))}
    out = []
    for key, info in sorted(names.items(), key=lambda kv: -kv[1]["count"]):
        match = customers.get(key, [])
        if len(match) == 1:
            sug = {"action": "CRM", "customer_id": match[0].id, "customer_name": match[0].name}
        elif key in buyers:
            sug = {"action": "RETAIL", "buyer_id": buyers[key].id}
        else:
            sug = {"action": "RETAIL"}
        out.append({"name": info["name"], "name_key": key, "rows": info["count"], "ambiguous_crm": len(match) > 1, "suggestion": sug})
    return out


def preview(db: Session, spreadsheet: Optional[str], default_year: int, connector: Any = None) -> dict[str, Any]:
    sid = resolve_spreadsheet_id(spreadsheet)
    parsed = parse_workbook(connector or build_connector(sid), default_year)
    return {"spreadsheet_id": sid, "tabs": parsed["tabs"], "totals": {k: len(parsed[k]) for k in ("vias", "assignments", "sales", "purchases", "funds")},
            "buyers": suggest_mappings(db, parsed["names"])}


def _resolve_mapping(db: Session, mappings: list[dict[str, Any]], names: dict[str, dict[str, Any]]) -> dict[str, tuple[Optional[int], Optional[int], bool]]:
    """name_key -> (customer_id, buyer_id, ignored). Mọi tên xuất hiện trong sheet phải được Admin map rõ ràng."""
    chosen = {svc.name_key(m["name"]): m for m in mappings}
    missing = [info["name"] for key, info in names.items() if key not in chosen]
    if missing:
        raise svc.MaterialsError(f"Còn {len(missing)} tên khách chưa được map (CRM / Khách lẻ / Bỏ qua): {', '.join(missing[:10])}")
    resolved: dict[str, tuple[Optional[int], Optional[int], bool]] = {}
    for key, info in names.items():
        m = chosen[key]
        action = m.get("action")
        if action == "IGNORE":
            resolved[key] = (None, None, True)
        elif action == "CRM":
            cid = m.get("customer_id")
            if not cid or db.get(Customer, cid) is None:
                raise svc.MaterialsError(f"Khách CRM của “{info['name']}” không tồn tại.")
            resolved[key] = (cid, None, False)
        elif action == "RETAIL":
            resolved[key] = (None, svc.get_or_create_buyer(db, info["name"]).id, False)  # chỉ tạo material_buyers, KHÔNG tạo Customer
        else:
            raise svc.MaterialsError(f"Hành động map của “{info['name']}” không hợp lệ.")
    return resolved


def confirm(db: Session, spreadsheet: Optional[str], default_year: int, mappings: list[dict[str, Any]], *, actor: str,
            connector: Any = None) -> dict[str, Any]:
    sid = resolve_spreadsheet_id(spreadsheet)
    parsed = parse_workbook(connector or build_connector(sid), default_year)  # đọc lại từ nguồn, không tin dữ liệu từ client
    party = _resolve_mapping(db, mappings, parsed["names"])

    def who(name: str) -> tuple[Optional[int], Optional[int], bool]:
        return party.get(svc.name_key(name), (None, None, False)) if name else (None, None, False)

    stats = {"vias": {"created": 0, "updated": 0, "unchanged": 0}, "assignments": {"created": 0, "updated": 0, "unchanged": 0},
             "sales": {"created": 0, "unchanged": 0, "ignored": 0}, "purchases": {"created": 0, "unchanged": 0},
             "funds": {"created": 0, "unchanged": 0}}
    for item in parsed["vias"]:
        cid, bid, _ = who(item["customer_name"])
        via = db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == item["fb_uid"]))
        created = via is None
        if created:
            via = MaterialVia(fb_uid=item["fb_uid"], status=item["status"])
            db.add(via)
        changed = created
        if not created and not item["email"] and via.email and "@" not in via.email:
            via.email, changed = None, True  # sửa bản ghi cũ bị nhận nhầm mật khẩu vào cột email
        for plain in ("email", "backup_email", "note"):
            if item[plain] and getattr(via, plain) != item[plain]:
                setattr(via, plain, item[plain])
                changed = True
        if via.status != item["status"]:
            via.status, changed = item["status"], True
        if (cid or bid) and (via.customer_id, via.buyer_id) != (cid, bid):
            via.customer_id, via.buyer_id, changed = cid, bid, True
        for api_name, column in svc.SECRET_FIELDS.items():
            if item[api_name] and (created or svc.decrypt_secret(getattr(via, column)) != item[api_name]):
                setattr(via, column, svc.encrypt_secret(item[api_name]))
                changed = True
        via.source_sheet_row = item["row"]
        stats["vias"]["created" if created else "updated" if changed else "unchanged"] += 1
    db.flush()
    via_ids = {v.fb_uid: v.id for v in db.scalars(select(MaterialVia))}
    existing: dict[str, list[MaterialAdAccountAssignment]] = {}
    by_key: dict[str, MaterialAdAccountAssignment] = {}
    for a in db.scalars(select(MaterialAdAccountAssignment).where(MaterialAdAccountAssignment.source_key.is_not(None))):
        existing.setdefault(a.ad_account_id, []).append(a)
        by_key[a.source_key] = a
    claimed: set[int] = set()
    for item in parsed["assignments"]:
        cid, bid, _ = who(item["customer_name"])
        row = by_key.get(item["source_key"])
        if row is None:  # bản ghi cũ bị lệch cột có source_key khác → khớp theo ad_account_id (ưu tiên cùng ngày cấp)
            free = [a for a in existing.get(item["ad_account_id"], []) if a.id not in claimed]
            row = next((a for a in free if a.assigned_date == item["assigned_date"]), free[0] if free else None)
        if row is None:
            db.add(MaterialAdAccountAssignment(
                assigned_date=item["assigned_date"], via_fb_uid=item["via_fb_uid"], via_id=via_ids.get(item["via_fb_uid"] or ""),
                ad_account_id=item["ad_account_id"], account_name=item["account_name"], customer_id=cid, buyer_id=bid,
                status=item["status"], flag_note=item["flag_note"], source_key=item["source_key"]))
            stats["assignments"]["created"] += 1
            continue
        claimed.add(row.id)
        changed = False
        wanted = {"assigned_date": item["assigned_date"], "via_fb_uid": item["via_fb_uid"], "via_id": via_ids.get(item["via_fb_uid"] or ""),
                  "account_name": item["account_name"], "flag_note": item["flag_note"]}
        for attr, value in wanted.items():
            if value is not None and getattr(row, attr) != value:
                setattr(row, attr, value)
                changed = True
        if (cid or bid) and (row.customer_id, row.buyer_id) != (cid, bid):
            row.customer_id, row.buyer_id, changed = cid, bid, True
        if row.status != item["status"]:
            row.status, changed = item["status"], True
        if row.source_key != item["source_key"] and item["source_key"] not in by_key:
            row.source_key, changed = item["source_key"], True
        stats["assignments"]["updated" if changed else "unchanged"] += 1
    for item in parsed["sales"]:
        cid, bid, ignored = who(item["buyer_name"])
        if ignored:
            stats["sales"]["ignored"] += 1
            continue
        if db.scalar(select(MaterialSale.id).where(MaterialSale.source_key == item["source_key"])):
            stats["sales"]["unchanged"] += 1
            continue
        price = svc.positive(item["unit_price_usd"], "Đơn giá", places=4)
        db.add(MaterialSale(
            sale_date=item["sale_date"], month_key=svc.month_key(item["sale_date"]), customer_id=cid, buyer_id=bid,
            item_type=item["item_type"], quantity=item["quantity"], unit_price_usd=price,
            total_usd=svc.sale_total(item["quantity"], price), payment_status=item["payment_status"], note=item["note"],
            created_by=actor, source_key=item["source_key"]))
        stats["sales"]["created"] += 1
    for item in parsed["purchases"]:
        if db.scalar(select(MaterialPurchase.id).where(MaterialPurchase.source_key == item["source_key"])):
            stats["purchases"]["unchanged"] += 1
            continue
        price = svc.positive(item["unit_price_vnd"], "Đơn giá nhập", places=2)
        db.add(MaterialPurchase(
            purchase_date=item["purchase_date"], month_key=svc.month_key(item["purchase_date"]), item_category=item["item_category"][:64],
            unit_price_vnd=price, quantity=item["quantity"], total_vnd=svc.purchase_total(item["quantity"], price),
            payment_status=item["payment_status"], created_by=actor, source_key=item["source_key"]))
        stats["purchases"]["created"] += 1
    for item in parsed["funds"]:
        if db.scalar(select(MaterialFundEntry.id).where(MaterialFundEntry.source_key == item["source_key"])):
            stats["funds"]["unchanged"] += 1
            continue
        db.add(MaterialFundEntry(
            entry_date=item["entry_date"], month_key=svc.month_key(item["entry_date"]),
            amount_vnd=svc.positive(item["amount_vnd"], "Số tiền", places=0), status=item["status"], created_by=actor, source_key=item["source_key"]))
        stats["funds"]["created"] += 1
    svc.audit(db, actor, "MATERIAL_IMPORT_CONFIRMED", "material_import", sid, {"stats": stats, "tabs": [t["title"] for t in parsed["tabs"] if t["status"] == "OK"]})
    return {"spreadsheet_id": sid, "stats": stats, "tabs": parsed["tabs"]}
