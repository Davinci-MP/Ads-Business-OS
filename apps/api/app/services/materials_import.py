"""D-113: đọc Google Sheet `Nguyên Liệu ` → xem trước → xác nhận import (idempotent). CHỈ ĐỌC Google Sheets.

Parser nhận cột theo TIÊU ĐỀ (không cố định vị trí) vì cấu trúc `BÁN T11` / `BÁN T12` khác nhau: đơn giá được bóc từ
tiêu đề cột số lượng (`VIA 7$`, `PAGE 5$`, `TKQC 10$`). Tab/cột không nhận diện được sẽ được báo rõ, không đoán.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.sheets import GoogleSheetsConnector, parse_spreadsheet_url
from app.models.customer import Customer
from app.models.materials import MaterialAdAccountAssignment, MaterialBuyer, MaterialSale, MaterialVia
from app.services import materials as svc

DEFAULT_SPREADSHEET_ID = "1xWsS7WO-D899MKrC5z-zwBQMF5s0wwPyugunwgARJYU"
HEADER_SCAN_ROWS = 15
SAMPLE_LIMIT = 8

# field -> (exact, words). Thứ tự khai báo = thứ tự ưu tiên chiếm cột.
VIA_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "email_password": (("pass mail", "mk mail", "mat khau mail", "hotmail pass", "pass hotmail", "mk hotmail", "mk email", "pass email", "email password"),
                       ("pass mail", "mk mail", "pass hotmail", "mk hotmail", "hotmail pass")),
    "backup_email": (("mail khoi phuc", "email khoi phuc", "mail kp", "email du phong", "mail du phong", "backup email", "backup"),
                     ("khoi phuc", "du phong", "backup")),
    "email": (("email", "mail", "hotmail"), ("email", "hotmail", "mail")),
    "fb_password": (("mk", "pass", "password", "mat khau", "mk fb", "pass fb", "mk via", "pass via"), ("mk", "pass", "password", "mat khau")),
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
    result: dict[str, Any] = {"tabs": [], "vias": [], "assignments": [], "sales": []}
    for sheet in connector.list_sheets():
        title = sheet["title"]
        kind = tab_kind(title)
        summary = {"title": title, "kind": kind, "status": "IGNORED", "columns": {}, "valid_rows": 0, "skipped_rows": 0, "skipped_samples": []}
        result["tabs"].append(summary)
        if kind == "IGNORED":
            summary["message"] = "Tab không thuộc phạm vi import (INFO VIA, INFO TKQC, BÁN T*)."
            continue
        if sheet.get("hidden"):
            summary["message"] = "Tab ẩn: bỏ qua."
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
        result["vias"].append({
            "fb_uid": uid, "row": offset, "status": status_of(cell(row, m.get("status"))), "customer_name": cell(row, m.get("customer")),
            "fb_password": cell(row, m.get("fb_password")), "two_fa": cell(row, m.get("two_fa")), "email": cell(row, m.get("email")),
            "email_password": cell(row, m.get("email_password")), "backup_email": cell(row, m.get("backup_email")),
            "cookie": cell(row, m.get("cookie")), "token": cell(row, m.get("token")), "note": cell(row, m.get("note"))})


def _parse_assignments(rows, title, summary, result, year):
    found = _header_or_fail(rows, TKQC_FIELDS, "ad_account", summary, "ID TKQC")
    if not found:
        return
    header_idx, m = found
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


def _parse_sales(rows, title, summary, result, year):
    found = None
    for r_idx, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        qty_cols = {}
        for i, h in enumerate(row):
            hit = PRICED_QTY.match(norm(h))
            if hit:
                qty_cols[i] = (ITEM_OF[hit.group(1)], Decimal(hit.group(2).replace(",", ".")))
        mapping = map_columns(row, SALE_FIELDS)
        if qty_cols and "buyer" in mapping:
            found = (r_idx, mapping, qty_cols)
            break
    if found is None:
        summary["status"] = "UNRECOGNIZED"
        summary["message"] = "Không thấy dòng tiêu đề có cột khách/JOB và cột số lượng kèm đơn giá (vd `VIA 7$`); tab này chưa được import."
        return
    header_idx, m, qty_cols = found
    summary["status"] = "OK"
    header = rows[header_idx]
    summary["columns"] = {**{f: str(header[i]).strip() for f, i in m.items()},
                          **{f"qty:{str(header[i]).strip()}": f"{t} × {p}$" for i, (t, p) in qty_cols.items()}}
    occurrences: dict[str, int] = {}
    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        buyer = cell(row, m["buyer"])
        if not any(str(c).strip() for c in row) or norm(buyer).startswith("tong"):
            continue
        if not buyer:
            _skip(summary, offset, "thiếu tên khách/JOB")
            continue
        day = parse_date(cell(row, m.get("date")), year)
        if day is None:
            _skip(summary, offset, "thiếu hoặc sai định dạng ngày")
            continue
        lines = [(t, p, parse_int(cell(row, i))) for i, (t, p) in qty_cols.items() if cell(row, i)]
        lines = [(t, p, q) for t, p, q in lines if q]
        if not lines:
            _skip(summary, offset, "không có số lượng hợp lệ")
            continue
        paid = norm(cell(row, m.get("payment"))) in PAID_WORDS
        for item, price, qty in lines:
            base = digest(title, day, norm(buyer), item, qty, price, paid)
            occurrences[base] = occurrences.get(base, 0) + 1
            summary["valid_rows"] += 1
            result["sales"].append({"source_key": digest(base, occurrences[base]), "sale_date": day, "buyer_name": buyer, "item_type": item,
                                    "quantity": qty, "unit_price_usd": price, "payment_status": "PAID" if paid else "UNPAID",
                                    "note": cell(row, m.get("note")) or None, "row": offset, "tab": title})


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
    return {"spreadsheet_id": sid, "tabs": parsed["tabs"], "totals": {k: len(parsed[k]) for k in ("vias", "assignments", "sales")},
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

    stats = {"vias": {"created": 0, "updated": 0, "unchanged": 0}, "assignments": {"created": 0, "unchanged": 0},
             "sales": {"created": 0, "unchanged": 0, "ignored": 0}}
    for item in parsed["vias"]:
        cid, bid, _ = who(item["customer_name"])
        via = db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == item["fb_uid"]))
        created = via is None
        if created:
            via = MaterialVia(fb_uid=item["fb_uid"], status=item["status"])
            db.add(via)
        changed = created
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
    for item in parsed["assignments"]:
        if db.scalar(select(MaterialAdAccountAssignment.id).where(MaterialAdAccountAssignment.source_key == item["source_key"])):
            stats["assignments"]["unchanged"] += 1
            continue
        cid, bid, _ = who(item["customer_name"])
        db.add(MaterialAdAccountAssignment(
            assigned_date=item["assigned_date"], via_fb_uid=item["via_fb_uid"], via_id=via_ids.get(item["via_fb_uid"] or ""),
            ad_account_id=item["ad_account_id"], account_name=item["account_name"], customer_id=cid, buyer_id=bid,
            status=item["status"], flag_note=item["flag_note"], source_key=item["source_key"]))
        stats["assignments"]["created"] += 1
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
    svc.audit(db, actor, "MATERIAL_IMPORT_CONFIRMED", "material_import", sid, {"stats": stats, "tabs": [t["title"] for t in parsed["tabs"] if t["status"] == "OK"]})
    return {"spreadsheet_id": sid, "stats": stats, "tabs": parsed["tabs"]}
