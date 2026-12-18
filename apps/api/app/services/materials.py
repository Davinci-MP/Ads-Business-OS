"""D-113: nghiệp vụ Kho & bán nguyên liệu. Tiền/số lượng/tỉ giá luôn Decimal, ROUND_HALF_UP, không float."""
from __future__ import annotations

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Iterable, Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.materials import (
    MaterialAdAccountAssignment, MaterialBuyer, MaterialFundEntry, MaterialPurchase, MaterialSale, MaterialSetting, MaterialVia,
)
from app.models.via import SyncedAdAccount

DEFAULT_RATE = Decimal("26000")
RATE_KEY = "usd_to_vnd_rate"
ITEM_TYPES = ("TKQC", "VIA", "PAGE", "OTHER")
SECRET_FIELDS = {  # tên API -> cột mã hóa
    "fb_password": "fb_password_enc", "two_fa": "two_fa_enc", "email_password": "email_password_enc",
    "cookie": "cookie_enc", "token": "token_enc",
}
USD2, VND0 = Decimal("0.01"), Decimal("1")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class MaterialsError(Exception):
    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.message, self.status_code = message, status_code


# ------------------------------------------------------------------ số & tháng
def dec(value: Any, label: str = "Giá trị") -> Decimal:
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise MaterialsError(f"{label} không hợp lệ.") from None
    if not number.is_finite():
        raise MaterialsError(f"{label} không hợp lệ.")
    return number


def positive(value: Any, label: str, *, places: int = 6, maximum: Decimal = Decimal("100000000000000")) -> Decimal:
    number = dec(value, label).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    if number <= 0 or number >= maximum:
        raise MaterialsError(f"{label} phải là số dương trong giới hạn lưu trữ.")
    return number


def month_key(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def check_month(value: Optional[str]) -> Optional[str]:
    if value in (None, "", "ALL"):
        return None
    if not MONTH_RE.match(value):
        raise MaterialsError("Tháng phải có dạng YYYY-MM hoặc ALL.")
    return value


def plain(value: Decimal) -> str:
    """Chuỗi thập phân thuần, bỏ số 0 thừa (không dạng khoa học)."""
    text = format(value.normalize(), "f")
    return text


def usd_str(value: Decimal) -> str:
    """USD hiển thị tối thiểu 2 chữ số thập phân, giữ tối đa 4 nếu đơn giá lẻ (vd 7.5 -> 7.50, 0.125 -> 0.125)."""
    text = plain(value)
    whole, _, frac = text.partition(".")
    return f"{whole}.{frac.ljust(2, '0')}"


def q_usd(value: Decimal) -> Decimal:
    return value.quantize(USD2, rounding=ROUND_HALF_UP)


def q_vnd(value: Decimal) -> Decimal:
    return value.quantize(VND0, rounding=ROUND_HALF_UP)


def sale_total(quantity: int, unit_price_usd: Decimal) -> Decimal:
    return Decimal(quantity) * unit_price_usd


def purchase_total(quantity: int, unit_price_vnd: Decimal) -> Decimal:
    return q_vnd(Decimal(quantity) * unit_price_vnd)


# ------------------------------------------------------------------ mã hóa secret VIA
def _fernet() -> Fernet:
    key = (settings.exchange_master_key or "").strip()
    if not key:
        raise MaterialsError("Chưa đặt ADSOS_EXCHANGE_MASTER_KEY nên không thể lưu thông tin nhạy cảm của VIA.", 503)
    try:
        return Fernet(key.encode("utf-8"))
    except Exception:
        raise MaterialsError("ADSOS_EXCHANGE_MASTER_KEY không phải Fernet key hợp lệ.", 503) from None


def encrypt_secret(value: Optional[str]) -> Optional[str]:
    text = (value or "").strip()
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii") if text else None


def decrypt_secret(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise MaterialsError("Không giải mã được dữ liệu (sai master key?).", 500) from None


def apply_via_secrets(via: MaterialVia, data: dict[str, Any]) -> None:
    """Ghi các trường nhạy cảm đã mã hóa. Giá trị None = giữ nguyên; chuỗi rỗng = xoá."""
    for api_name, column in SECRET_FIELDS.items():
        if api_name in data and data[api_name] is not None:
            setattr(via, column, encrypt_secret(data[api_name]))


def serialize_via(via: MaterialVia, labels: dict[str, str]) -> dict[str, Any]:
    """Bản list: KHÔNG có plaintext hay ciphertext; chỉ cờ has_*."""
    return {
        "id": via.id, "fb_uid": via.fb_uid, "status": via.status, "customer_id": via.customer_id, "buyer_id": via.buyer_id,
        "buyer_label": labels.get(buyer_key(via.customer_id, via.buyer_id)), "email": via.email, "backup_email": via.backup_email,
        "note": via.note, "source_sheet_row": via.source_sheet_row,
        **{f"has_{name}": bool(getattr(via, col)) for name, col in SECRET_FIELDS.items()},
        "created_at": via.created_at.isoformat() if via.created_at else None,
    }


def reveal_via(via: MaterialVia) -> dict[str, Any]:
    return {"id": via.id, "fb_uid": via.fb_uid, **{name: decrypt_secret(getattr(via, col)) for name, col in SECRET_FIELDS.items()}}


# ------------------------------------------------------------------ khách (CRM hoặc khách lẻ)
def name_key(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip()).casefold()


def buyer_key(customer_id: Optional[int], buyer_id: Optional[int]) -> Optional[str]:
    if customer_id:
        return f"C{customer_id}"
    if buyer_id:
        return f"B{buyer_id}"
    return None


def buyer_labels(db: Session, rows: Iterable[Any]) -> dict[str, str]:
    cust_ids = {r.customer_id for r in rows if r.customer_id}
    buyer_ids = {r.buyer_id for r in rows if r.buyer_id}
    labels: dict[str, str] = {}
    if cust_ids:
        labels.update({f"C{c.id}": c.name for c in db.scalars(select(Customer).where(Customer.id.in_(cust_ids)))})
    if buyer_ids:
        labels.update({f"B{b.id}": b.name for b in db.scalars(select(MaterialBuyer).where(MaterialBuyer.id.in_(buyer_ids)))})
    return labels


def get_or_create_buyer(db: Session, name: str, *, contact: Optional[str] = None) -> MaterialBuyer:
    clean = re.sub(r"\s+", " ", (name or "").strip())
    if not clean:
        raise MaterialsError("Tên khách lẻ không được để trống.")
    key = name_key(clean)
    buyer = db.scalar(select(MaterialBuyer).where(MaterialBuyer.name_key == key))
    if buyer is None:
        buyer = MaterialBuyer(name=clean[:255], name_key=key[:255], contact=contact)
        db.add(buyer)
        db.flush()
    return buyer


def resolve_party(db: Session, *, customer_id: Optional[int], buyer_id: Optional[int], buyer_name: Optional[str],
                  required: bool = True) -> tuple[Optional[int], Optional[int]]:
    """Trả (customer_id, buyer_id) — đúng 1 trong 2 (hoặc không có nếu required=False). Không bao giờ tạo Customer."""
    given = [x for x in (customer_id, buyer_id, (buyer_name or "").strip() or None) if x]
    if len(given) > 1:
        raise MaterialsError("Chỉ chọn một: khách CRM, khách lẻ có sẵn hoặc tên khách lẻ mới.")
    if not given:
        if required:
            raise MaterialsError("Cần chọn khách CRM hoặc khách lẻ.")
        return None, None
    if customer_id:
        if db.get(Customer, customer_id) is None:
            raise MaterialsError("Không tìm thấy khách CRM.", 404)
        return customer_id, None
    if buyer_id:
        if db.get(MaterialBuyer, buyer_id) is None:
            raise MaterialsError("Không tìm thấy khách lẻ.", 404)
        return None, buyer_id
    return None, get_or_create_buyer(db, buyer_name or "").id


def audit(db: Session, actor: str, action: str, entity: str, entity_id: Any, detail: dict[str, Any]) -> None:
    db.add(AuditLog(actor=actor, action=action, entity_type=entity, entity_id=str(entity_id), detail=detail))


# ------------------------------------------------------------------ tỉ giá
def get_rate(db: Session, month: Optional[str] = None) -> Decimal:
    for key in ([f"{RATE_KEY}:{month}"] if month else []) + [RATE_KEY]:
        row = db.get(MaterialSetting, key)
        if row is not None:
            return positive(row.value, "Tỉ giá", places=4)
    return DEFAULT_RATE


def set_rate(db: Session, rate: Any, *, month: Optional[str], actor: str) -> Decimal:
    value = positive(rate, "Tỉ giá", places=4, maximum=Decimal("1000000000"))
    key = f"{RATE_KEY}:{month}" if month else RATE_KEY
    row = db.get(MaterialSetting, key)
    before = row.value if row is not None else None
    if row is None:
        db.add(MaterialSetting(key=key, value=format(value, "f"), updated_by=actor))
    else:
        row.value, row.updated_by = format(value, "f"), actor
    audit(db, actor, "MATERIAL_RATE_SET", "material_setting", key, {"month": month, "before": before, "after": plain(value)})
    return value


# ------------------------------------------------------------------ báo cáo (tương đương tab BÁO CÁO)
def _ratio_pct(numerator: Decimal, denominator: Decimal) -> Optional[Decimal]:
    if denominator == 0:
        return None
    return (numerator / denominator * 100).quantize(USD2, rounding=ROUND_HALF_UP)


def build_report(db: Session, month: Optional[str], rate: Decimal) -> dict[str, Any]:
    month = check_month(month)
    if rate <= 0:
        raise MaterialsError("Tỉ giá phải dương.")

    def month_filter(stmt, col):
        return stmt.where(col == month) if month else stmt

    sales = db.scalars(month_filter(select(MaterialSale), MaterialSale.month_key)).all()
    purchases = db.scalars(month_filter(select(MaterialPurchase), MaterialPurchase.month_key)).all()
    funds = db.scalars(month_filter(select(MaterialFundEntry), MaterialFundEntry.month_key)).all()

    fund_vnd = sum((f.amount_vnd for f in funds if f.status == "DONE"), Decimal(0))
    fund_pending_vnd = sum((f.amount_vnd for f in funds if f.status != "DONE"), Decimal(0))
    purchase_vnd = sum((p.total_vnd for p in purchases), Decimal(0))
    revenue_usd = sum((s.total_usd for s in sales), Decimal(0))
    paid_usd = sum((s.total_usd for s in sales if s.payment_status == "PAID"), Decimal(0))
    debt_usd = revenue_usd - paid_usd
    purchase_usd = purchase_vnd / rate
    fund_usd = fund_vnd / rate

    def pair(usd: Decimal) -> tuple[str, str]:
        return str(q_usd(usd)), str(q_vnd(usd * rate))

    expected_usd = revenue_usd - purchase_usd
    realized_usd = paid_usd - purchase_usd
    balance_usd = fund_usd - purchase_usd + paid_usd
    margin = _ratio_pct(expected_usd, purchase_usd)
    collection = _ratio_pct(paid_usd, revenue_usd)  # "Tỷ lệ thu hồi nợ" của tab BÁO CÁO

    labels = buyer_labels(db, sales)
    debts: dict[str, dict[str, Any]] = {}
    for s in sales:
        if s.payment_status == "PAID":
            continue
        key = buyer_key(s.customer_id, s.buyer_id) or "?"
        row = debts.setdefault(key, {"customer_id": s.customer_id, "buyer_id": s.buyer_id, "label": labels.get(key, "Không rõ"),
                                      "kind": "CRM" if s.customer_id else "RETAIL", "orders": 0, "debt_usd": Decimal(0)})
        row["orders"] += 1
        row["debt_usd"] += s.total_usd
    debt_rows = sorted(debts.values(), key=lambda r: r["debt_usd"], reverse=True)
    for row in debt_rows:
        row["debt_vnd"] = str(q_vnd(row["debt_usd"] * rate))
        row["debt_usd"] = str(q_usd(row["debt_usd"]))

    by_sale: dict[str, dict[str, Decimal]] = {}
    for s in sales:
        slot = by_sale.setdefault(s.item_type, {"quantity": Decimal(0), "total_usd": Decimal(0)})
        slot["quantity"] += s.quantity
        slot["total_usd"] += s.total_usd
    by_purchase: dict[str, dict[str, Decimal]] = {}
    for p in purchases:
        slot = by_purchase.setdefault(p.item_category, {"quantity": Decimal(0), "total_vnd": Decimal(0)})
        slot["quantity"] += p.quantity
        slot["total_vnd"] += p.total_vnd

    rev, paid, debt = pair(revenue_usd), pair(paid_usd), pair(debt_usd)
    exp, real, bal = pair(expected_usd), pair(realized_usd), pair(balance_usd)
    return {
        "month": month or "ALL", "exchange_rate": plain(rate),
        "total_fund_vnd": str(q_vnd(fund_vnd)), "total_fund_usd": str(q_usd(fund_usd)), "pending_fund_vnd": str(q_vnd(fund_pending_vnd)),
        "total_purchase_vnd": str(q_vnd(purchase_vnd)), "total_purchase_usd": str(q_usd(purchase_usd)),
        "total_revenue_usd": rev[0], "total_revenue_vnd": rev[1], "paid_revenue_usd": paid[0], "paid_revenue_vnd": paid[1],
        "unpaid_debt_usd": debt[0], "unpaid_debt_vnd": debt[1],
        "expected_profit_usd": exp[0], "expected_profit_vnd": exp[1], "realized_profit_usd": real[0], "realized_profit_vnd": real[1],
        "fund_balance_usd": bal[0], "fund_balance_vnd": bal[1],
        "profit_margin_pct": str(margin) if margin is not None else None,
        "collection_rate_pct": str(collection) if collection is not None else None,
        "debts": debt_rows,
        "sales_by_item": {k: {"quantity": int(v["quantity"]), "total_usd": str(q_usd(v["total_usd"]))} for k, v in sorted(by_sale.items())},
        "purchases_by_item": {k: {"quantity": int(v["quantity"]), "total_vnd": str(q_vnd(v["total_vnd"]))} for k, v in sorted(by_purchase.items())},
    }


# ------------------------------------------------------------------ SMIT sync
def normalize_act_id(value: Any) -> str:
    return re.sub(r"^act_", "", str(value or "").strip(), flags=re.IGNORECASE)


def crm_status_map(db: Session, ad_account_ids: Iterable[str]) -> dict[str, str]:
    ids = {normalize_act_id(i) for i in ad_account_ids if i}
    if not ids:
        return {}
    wanted = ids | {f"act_{i}" for i in ids}
    rows = db.execute(select(SyncedAdAccount.act_id, SyncedAdAccount.status_dot).where(SyncedAdAccount.act_id.in_(wanted)))
    return {normalize_act_id(act): status for act, status in rows}


# ------------------------------------------------------------------ Import dàn VIA (`|`) — tái dùng parser của /vias
MAX_IMPORT_LINES = 500
UID_RE = re.compile(r"^\d{5,20}$")
MAX_CHECK_BATCH = 100
CHECK_WORKERS = 5
CHECK_TIMEOUT = 6.0
CHECK_TRANSPORT: Any = None  # test có thể gán httpx.MockTransport; production để None


# ------------------------------------------------------------------ ID TKQC (Tab 4: cấp phát) — parse dùng chung
AD_ACCOUNT_RE = re.compile(r"^\d{12,18}$")
_AD_LIST_RE = re.compile(r"^(?:act_)?\d{12,18}(?:\s*,\s*(?:act_)?\d{12,18})*$", re.IGNORECASE)
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def today_vn() -> date:
    return datetime.now(VN_TZ).date()


def split_trailing_ad_accounts(raw: str) -> tuple[str, list[str]]:
    """Nếu cột cuối của dòng VIA (từ cột thứ 3 trở đi) là ID TKQC (12–18 số, có thể `act_`, nhiều ID cách nhau dấu phẩy)
    thì tách nó ra để parser VIA cũ không nhầm thành 2FA/mật khẩu. Dòng không có cột như vậy giữ nguyên 100%."""
    parts = raw.split("|")
    if len(parts) >= 3 and _AD_LIST_RE.fullmatch(parts[-1].strip()):
        ids = [normalize_act_id(x) for x in parts[-1].split(",")]
        return "|".join(parts[:-1]), list(dict.fromkeys(ids))
    return raw, []


def parse_ad_account_ids(cell: str) -> tuple[list[str], list[str]]:
    """Ô TKQC đi kèm: nhiều ID cách nhau dấu phẩy/khoảng trắng/chấm phẩy. Trả (ids hợp lệ không trùng, token sai)."""
    good: list[str] = []
    bad: list[str] = []
    for token in re.split(r"[,;\s]+", cell or ""):
        if not token:
            continue
        clean = normalize_act_id(token)
        (good if AD_ACCOUNT_RE.fullmatch(clean) else bad).append(clean if AD_ACCOUNT_RE.fullmatch(clean) else token)
    return list(dict.fromkeys(good)), bad


def _attach_side_ad_accounts(rows: list[dict[str, Any]], errors: list[dict[str, Any]], ad_accounts_text: str) -> None:
    """Ô `TKQC đi kèm`: dòng thứ n của ô ứng với dòng thứ n của nội dung VIA (tính cả dòng trống)."""
    if not (ad_accounts_text or "").strip():
        return
    by_line = {r["line"]: r for r in rows}
    for number, cell in enumerate((ad_accounts_text or "").splitlines(), start=1):
        if not cell.strip():
            continue
        ids, bad = parse_ad_account_ids(cell)
        if bad:
            errors.append({"line": number, "reason": f"Ô TKQC đi kèm: ID không hợp lệ (cần 12–18 chữ số): {', '.join(bad[:3])}."})
            continue
        row = by_line.get(number)
        if row is None:
            errors.append({"line": number, "reason": "Ô TKQC đi kèm: không có dòng VIA hợp lệ tương ứng."})
            continue
        row["ad_accounts"] = list(dict.fromkeys([*row["ad_accounts"], *ids]))


def upsert_assignment(db: Session, *, ad_account_id: str, account_name: Optional[str] = None, via: Optional[MaterialVia] = None,
                      via_fb_uid: Optional[str] = None, assigned_date: Optional[date] = None, status: str = "LIVE",
                      customer_id: Optional[int] = None, buyer_id: Optional[int] = None) -> str:
    """Upsert theo ad_account_id → 'created' | 'updated' | 'skipped'. Dòng đã có chỉ được BỔ SUNG ô đang trống
    (tên TK, VIA, khách); ngày cấp và trạng thái của dòng cũ giữ nguyên; không ghi đè khách/VIA/trạng thái đã có."""
    act = normalize_act_id(ad_account_id)
    uid = via.fb_uid if via is not None else ((via_fb_uid or "").strip() or None)
    row = db.scalar(select(MaterialAdAccountAssignment).where(MaterialAdAccountAssignment.ad_account_id == act)
                    .order_by(MaterialAdAccountAssignment.id))
    if row is None:
        db.add(MaterialAdAccountAssignment(
            assigned_date=assigned_date, via_fb_uid=uid, via_id=via.id if via is not None else None, ad_account_id=act,
            account_name=(account_name or None), customer_id=customer_id, buyer_id=buyer_id, status=status))
        return "created"
    changed = False
    if account_name and not row.account_name:
        row.account_name, changed = account_name, True
    if uid and not row.via_fb_uid:
        row.via_fb_uid, row.via_id, changed = uid, via.id if via is not None else None, True
    elif uid and row.via_fb_uid == uid and row.via_id is None and via is not None:
        row.via_id, changed = via.id, True
    if (customer_id or buyer_id) and not (row.customer_id or row.buyer_id):
        row.customer_id, row.buyer_id, changed = customer_id, buyer_id, True
    return "updated" if changed else "skipped"


def parse_assignment_import_text(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Mỗi dòng: `ID_TKQC` | `ID_TKQC|TEN_TK` | `ID_TKQC|TEN_TK|ID_VIA` | `ID_TKQC|ID_VIA`; cuối dòng có thể thêm `LIVE`/`DIE`.
    Cột 2 chỉ gồm chữ số (5–20) và không có cột 3 thì hiểu là ID VIA."""
    lines = (text or "").splitlines()
    if len([ln for ln in lines if ln.strip()]) > MAX_IMPORT_LINES:
        raise MaterialsError(f"Tối đa {MAX_IMPORT_LINES} dòng mỗi lần import.")
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith(("#", "//")):
            continue
        parts = [p.strip() for p in line.split("|")]
        status: Optional[str] = None
        if len(parts) > 1 and parts[-1].upper() in ("LIVE", "DIE"):
            status = parts.pop().upper()
        act = normalize_act_id(parts[0])
        if not AD_ACCOUNT_RE.fullmatch(act):
            errors.append({"line": number, "reason": "ID TKQC phải là 12–18 chữ số (có thể có tiền tố act_)."})
            continue
        rest = parts[1:]
        if len(rest) > 2:
            errors.append({"line": number, "reason": "Quá nhiều cột (tối đa ID_TKQC|TEN_TK|ID_VIA, kèm LIVE/DIE ở cuối)."})
            continue
        name = uid = ""
        if len(rest) == 2:
            name, uid = rest
        elif len(rest) == 1:
            if UID_RE.fullmatch(rest[0]):
                uid = rest[0]
            else:
                name = rest[0]
        if uid and not UID_RE.fullmatch(uid):
            errors.append({"line": number, "reason": "ID VIA phải là dãy số (5–20 chữ số)."})
            continue
        if len(name) > 255:
            errors.append({"line": number, "reason": "Tên TK tối đa 255 ký tự."})
            continue
        if act in seen:
            errors.append({"line": number, "reason": f"ID TKQC {act} bị trùng trong nội dung dán."})
            continue
        seen.add(act)
        rows.append({"line": number, "ad_account_id": act, "account_name": name, "via_fb_uid": uid, "status": status})
    return rows, errors


def import_assignment_text(db: Session, text: str, *, actor: str, default_date: Optional[date], default_status: str,
                           customer_id: Optional[int], buyer_id: Optional[int]) -> dict[str, Any]:
    """Import hàng loạt TKQC mua riêng (không kèm VIA) vào Tab 4. Một transaction; AuditLog chỉ ghi số liệu."""
    if default_status not in ("LIVE", "DIE"):
        raise MaterialsError("Trạng thái mặc định chỉ nhận LIVE hoặc DIE.")
    cid, bid = resolve_party(db, customer_id=customer_id, buyer_id=buyer_id, buyer_name=None, required=False)
    day = default_date or today_vn()
    rows, errors = parse_assignment_import_text(text)
    stats = {"created": 0, "updated": 0, "skipped": 0}
    via_unmatched = 0
    for item in rows:
        via = db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == item["via_fb_uid"])) if item["via_fb_uid"] else None
        if item["via_fb_uid"] and via is None:
            via_unmatched += 1  # vẫn lưu UID; chưa có trong Kho VIA nên chưa nối via_id
        outcome = upsert_assignment(
            db, ad_account_id=item["ad_account_id"], account_name=item["account_name"], via=via, via_fb_uid=item["via_fb_uid"],
            assigned_date=day, status=item["status"] or default_status, customer_id=cid, buyer_id=bid)
        stats[outcome] += 1
    db.flush()
    audit(db, actor, "MATERIAL_ASSIGNMENT_IMPORT", "material_assignment", "bulk", {
        "stats": stats, "errors": len(errors), "lines": len(rows) + len(errors), "via_unmatched": via_unmatched,
        "default_status": default_status, "default_date": day.isoformat(), "customer_id": cid, "buyer_id": bid})
    return {**stats, "via_unmatched": via_unmatched, "errors": errors}



def parse_via_import_text(text: str, ad_accounts_text: str = "") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Dán nhiều dòng `UID|MK|2FA|HOTMAIL|PASS_MAIL|MAIL_BACKUP|COOKIE|TOKEN` (số cột linh hoạt).
    Dùng lại `parse_via_string_line` của /vias để nhận diện cookie/token/mail/2FA ở vị trí bất kỳ."""
    from app.services.via_manager import parse_via_string_line  # import trễ: module /vias nặng

    lines = (text or "").splitlines()
    if len([ln for ln in lines if ln.strip()]) > MAX_IMPORT_LINES:
        raise MaterialsError(f"Tối đa {MAX_IMPORT_LINES} dòng mỗi lần import.")
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, raw in enumerate(lines, start=1):
        if not raw.strip() or raw.strip().startswith(("#", "//")):
            continue
        raw, inline_ids = split_trailing_ad_accounts(raw)  # `...|ID_TKQC` hoặc `...|ID1,ID2` ở cột cuối
        parsed = parse_via_string_line(raw)
        if parsed is None:
            errors.append({"line": number, "reason": "Dòng cần ít nhất UID|MK."})
            continue
        uid = re.sub(r"\s", "", parsed["uid"])
        if not UID_RE.fullmatch(uid):
            errors.append({"line": number, "reason": "UID phải là dãy số (5–20 chữ số)."})
            continue
        if uid in seen:
            errors.append({"line": number, "reason": f"UID {uid} bị trùng trong nội dung dán."})
            continue
        seen.add(uid)
        email, backup = parsed["email"], parsed["backup_email"]
        rows.append({
            "line": number, "fb_uid": uid, "fb_password": parsed["password"], "two_fa": parsed["two_fa_secret"],
            "email": email if "@" in email else "", "email_password": parsed["email_password"],
            "backup_email": backup if "@" in backup else "", "cookie": parsed["cookie"], "token": parsed["access_token"] or "",
            "ad_accounts": inline_ids,
        })
    _attach_side_ad_accounts(rows, errors, ad_accounts_text)
    return rows, errors


def import_via_text(db: Session, text: str, *, actor: str, ad_accounts_text: str = "") -> dict[str, Any]:
    """Upsert theo fb_uid; trường bí mật mã hóa Fernet; ô trống không ghi đè dữ liệu cũ. Không ghi giá trị bí mật vào log.
    ID TKQC đi kèm (cột cuối hoặc ô `TKQC đi kèm`) được upsert sang Tab 4 trong cùng transaction."""
    rows, errors = parse_via_import_text(text, ad_accounts_text)
    stats = {"created": 0, "updated": 0, "unchanged": 0}
    pairs: list[tuple[MaterialVia, list[str]]] = []
    for item in rows:
        via = db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == item["fb_uid"]))
        created = via is None
        if created:
            via = MaterialVia(fb_uid=item["fb_uid"], status="LIVE")
            db.add(via)
        changed = created
        for plain in ("email", "backup_email"):
            if item[plain] and getattr(via, plain) != item[plain]:
                setattr(via, plain, item[plain])
                changed = True
        for api_name, column in SECRET_FIELDS.items():
            value = item[api_name]
            if value and (created or decrypt_secret(getattr(via, column)) != value):
                setattr(via, column, encrypt_secret(value))
                changed = True
        stats["created" if created else "updated" if changed else "unchanged"] += 1
        if item["ad_accounts"]:
            pairs.append((via, item["ad_accounts"]))
    db.flush()  # cần via.id để nối TKQC
    ad_stats = {"assignments_created": 0, "assignments_updated": 0, "assignments_skipped": 0}
    day = today_vn()
    for via, ids in pairs:
        for act in ids:
            outcome = upsert_assignment(db, ad_account_id=act, via=via, assigned_date=day, status=via.status or "LIVE",
                                        customer_id=via.customer_id, buyer_id=via.buyer_id)
            ad_stats[f"assignments_{outcome}"] += 1
    db.flush()
    audit(db, actor, "MATERIAL_VIA_TEXT_IMPORTED", "material_via", "bulk", {
        "stats": stats, **ad_stats, "errors": len(errors), "lines": len(rows) + len(errors)})
    return {**stats, **ad_stats, "errors": errors}


# ------------------------------------------------------------------ Check Live UID (công khai, KHÔNG gửi cookie/token/mật khẩu)
def classify_uid_picture(uid: str, transport: Any = None) -> str:
    """LIVE / DIE / UNKNOWN từ ảnh đại diện công khai của UID. Lỗi mạng/timeout/5xx/429 → UNKNOWN (không bao giờ đoán DIE)."""
    import httpx

    kwargs: dict[str, Any] = {"timeout": CHECK_TIMEOUT, "headers": {"User-Agent": "Mozilla/5.0 (compatible; AdsOS-UIDCheck)"}}
    transport = transport if transport is not None else CHECK_TRANSPORT
    if transport is not None:
        kwargs["transport"] = transport
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.get(f"https://graph.facebook.com/{uid}/picture?type=normal", follow_redirects=False)
    except httpx.HTTPError:
        return "UNKNOWN"
    code = resp.status_code
    if code in (301, 302, 303, 307, 308):
        loc = resp.headers.get("location", "").lower()
        if "silhouette" in loc or "static.xx.fbcdn.net" in loc:
            return "DIE"
        if "scontent" in loc or "fbcdn.net" in loc:
            return "LIVE"
        return "UNKNOWN"
    if code == 200:
        return "LIVE" if "image" in resp.headers.get("content-type", "").lower() else "UNKNOWN"
    if code in (400, 404):
        return "DIE"
    return "UNKNOWN"


def check_live(db: Session, vias: list[MaterialVia], *, actor: str, transport: Any = None) -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor

    if not vias:
        raise MaterialsError("Chưa chọn VIA nào để check.")
    if len(vias) > MAX_CHECK_BATCH:
        raise MaterialsError(f"Mỗi lượt check tối đa {MAX_CHECK_BATCH} VIA.")
    with ThreadPoolExecutor(max_workers=CHECK_WORKERS) as pool:
        verdicts = list(pool.map(lambda v: classify_uid_picture(v.fb_uid, transport), vias))
    stats = {"checked": len(vias), "live": 0, "die": 0, "unknown": 0}
    results = []
    for via, verdict in zip(vias, verdicts):
        if verdict in ("LIVE", "DIE"):
            stats[verdict.lower()] += 1
            via.status = verdict
        else:
            stats["unknown"] += 1  # giữ nguyên trạng thái cũ
        results.append({"id": via.id, "fb_uid": via.fb_uid, "result": verdict, "status": via.status})
    audit(db, actor, "MATERIAL_VIA_CHECK_LIVE", "material_via", "bulk", {"stats": stats})
    return {**stats, "results": results}


# ------------------------------------------------------------------ Xuất hàng: gán khách cho các VIA + 1 đơn bán
def sell_vias(db: Session, vias: list[MaterialVia], *, sale_date: date, customer_id: Optional[int], buyer_id: Optional[int],
              buyer_name: Optional[str], unit_price_usd: Any, payment_status: str, note: Optional[str], actor: str) -> MaterialSale:
    """Một transaction (caller commit): gán khách, tạo 1 đơn VIA = len(vias) × đơn giá (Decimal), ghi AuditLog."""
    if not vias:
        raise MaterialsError("Chưa chọn VIA nào để xuất.")
    cid, bid = resolve_party(db, customer_id=customer_id, buyer_id=buyer_id, buyer_name=buyer_name)
    price = positive(unit_price_usd, "Đơn giá", places=4)
    uids = [v.fb_uid for v in vias]
    text = f"Xuất {len(uids)} VIA: {', '.join(uids)}"
    if note and note.strip():
        text = f"{note.strip()} | {text}"
    sale = MaterialSale(
        sale_date=sale_date, month_key=month_key(sale_date), customer_id=cid, buyer_id=bid, item_type="VIA", quantity=len(vias),
        unit_price_usd=price, total_usd=sale_total(len(vias), price), payment_status=payment_status, note=text, created_by=actor)
    db.add(sale)
    for via in vias:
        via.customer_id, via.buyer_id = cid, bid
    db.flush()
    audit(db, actor, "MATERIAL_VIA_SOLD", "material_sale", sale.id, {
        "via_ids": [v.id for v in vias], "fb_uids": uids, "customer_id": cid, "buyer_id": bid, "quantity": len(vias),
        "unit_price_usd": plain(price), "total_usd": plain(sale.total_usd), "payment_status": payment_status})
    return sale


# ------------------------------------------------------------------ Xuất file .txt đầy đủ thông tin VIA
EXPORT_COLUMNS_FULL = ("fb_password", "two_fa", "email", "email_password", "backup_email", "cookie", "token")
EXPORT_COLUMNS_COMPACT = ("fb_password", "two_fa", "email", "email_password", "backup_email")  # bỏ cookie/token (rất dài)


def _one_line(value: Optional[str]) -> str:
    return re.sub(r"[\r\n]+", " ", (value or "").strip())


def export_via_lines(vias: list[MaterialVia], fmt: str = "full") -> str:
    """Mỗi VIA đúng 1 dòng `UID|MK|2FA|HOTMAIL|PASS_MAIL|MAIL_BACKUP|COOKIE|TOKEN`; trường trống giữ nguyên ô rỗng (không lệch cột)."""
    columns = EXPORT_COLUMNS_COMPACT if fmt == "compact" else EXPORT_COLUMNS_FULL
    lines = []
    for via in vias:
        revealed = reveal_via(via)
        values = {**revealed, "email": via.email, "backup_email": via.backup_email}
        lines.append("|".join([via.fb_uid, *(_one_line(values.get(c)) for c in columns)]))
    return "\n".join(lines) + "\n"
