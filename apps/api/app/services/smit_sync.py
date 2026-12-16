"""Đồng bộ TKQC từ SMIT Ads Check V6 (D-108): chuẩn hóa dữ liệu + upsert an toàn vào synced_ad_accounts.

Chỉ cập nhật trạng thái & chỉ số vận hành. KHÔNG bao giờ đổi customer_id, via_profile_id, holder VIA,
service_fee_rate hay liên kết khách. TK chưa có trong CRM bị bỏ qua (via_profile_id bắt buộc, không bịa VIA).
Số tiền luôn là Decimal (ROUND_HALF_UP, 2 chữ số), dữ liệu thiếu/không hiểu -> giữ giá trị cũ, không ghi 0.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.finance import AuditLog
from app.models.via import SyncedAdAccount
from app.services.via_manager import normalize_account_status_and_dot

MAX_ACCOUNTS = 2000
MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_LISTED = 100  # số dòng skipped/errors trả về tối đa

_UNLIMITED = re.compile(r"không\s*giới\s*hạn|khong\s*gioi\s*han|unlimited|no\s*limit|∞", re.I)
_EMPTY_TOKENS = {"", "-", "—", "–", "n/a", "na", "null", "none"}


def _fold(text: Any) -> str:
    """Hạ chữ thường + bỏ dấu tiếng Việt để so khớp tiêu đề/trạng thái."""
    raw = unicodedata.normalize("NFD", str(text or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in raw if unicodedata.category(ch) != "Mn").lower().strip()


# ------------------------------------------------------------------ chuẩn hóa từng trường

_ACT = re.compile(r"act_(\d{5,25})", re.I)
_DIGITS = re.compile(r"(?<!\d)(\d{9,25})(?!\d)")


def split_account_text(raw: Any) -> tuple[Optional[str], Optional[str]]:
    """'Tên TK\\n123456789' | 'act_123' | '123456789' -> (account_id không có 'act_', tên còn lại hoặc None).

    ID lưu trong DB KHÔNG có tiền tố act_ (khớp SyncedAdAccount.act_id)."""
    text = str(raw or "").strip()
    if not text:
        return None, None
    m = _ACT.search(text)
    if m:
        account_id, span = m.group(1), m.span()
    else:
        hits = list(_DIGITS.finditer(text))
        if not hits:
            return None, text or None
        m = hits[-1]
        account_id, span = m.group(1), m.span()
    name = re.sub(r"\s+", " ", (text[:span[0]] + " " + text[span[1]:]).replace("\n", " ")).strip(" -–|·:,") or None
    return account_id, name


def parse_money(raw: Any, *, unlimited_as_zero: bool = False) -> Optional[Decimal]:
    """'1.234.567 ₫', '$1,234.50', '1.234,56', '1,234' -> Decimal(2 chữ số). Rỗng/không hiểu -> None.

    'Không giới hạn' -> Decimal(0) khi unlimited_as_zero (DB dùng 0 = không giới hạn), ngược lại None."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, Decimal)):
        value = Decimal(raw)
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if isinstance(raw, float):
        return Decimal(str(raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text = str(raw).strip()
    if text.casefold() in _EMPTY_TOKENS:
        return None
    if _UNLIMITED.search(text):
        return Decimal("0.00") if unlimited_as_zero else None
    negative = text.startswith("-") or text.startswith("(") or "−" in text[:2]
    core = re.sub(r"[^\d.,]", "", text)
    if not re.search(r"\d", core):
        return None
    core = core.strip(".,")
    if "." in core and "," in core:
        dec_sep = "." if core.rfind(".") > core.rfind(",") else ","
        thou_sep = "," if dec_sep == "." else "."
        core = core.replace(thou_sep, "").replace(dec_sep, ".")
    else:
        sep = "." if "." in core else ("," if "," in core else None)
        if sep:
            parts = core.split(sep)
            if len(parts) > 2 or (len(parts[-1]) == 3 and parts[0].lstrip('0') != ""):  # nhiều nhóm hoặc đúng 3 số cuối (phần nguyên khác 0) -> phân cách hàng nghìn
                core = "".join(parts)
            else:
                core = ".".join(parts)
    try:
        value = Decimal(core)
    except InvalidOperation:
        return None
    return (-value if negative else value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


_VN_STATUS = (
    # (từ khóa đã bỏ dấu, status_dot) - kiểm tra cụm DIE/WARNING trước để "khong hoat dong" không rơi vào LIVE
    (("vo hieu", "bi khoa", "da khoa", "disabled", "locked", "closed", "da dong", "die"), "DIE"),
    (("khong hoat dong", "ngung hoat dong", "inactive"), "DIE"),
    (("no thue", "chua thanh toan", "unsettled", "grace", "cho xem xet", "dang xem xet", "in_review", "in review",
      "pending", "canh bao", "warning", "rui ro", "risk", "nguy co", "can xac minh", "bi han che", "restricted"), "WARNING"),
    (("dang hoat dong", "hoat dong", "active", "live", "binh thuong"), "LIVE"),
)


def map_status(raw: Any) -> Optional[tuple[int, str]]:
    """Trạng thái SMIT (Việt/Anh, không phân biệt hoa thường) -> (account_status, status_dot). Không hiểu -> None."""
    text = _fold(raw)
    if text in _EMPTY_TOKENS:
        return None
    if re.fullmatch(r"\d{1,3}", text):
        return normalize_account_status_and_dot(int(text))
    for needles, dot in _VN_STATUS:
        if any(n in text for n in needles):
            return {"LIVE": (1, "LIVE"), "DIE": (2, "DIE"), "WARNING": (3, "WARNING")}[dot]
    return None


def clean_currency(raw: Any) -> Optional[str]:
    text = str(raw or "").strip().upper()
    if text in {"₫", "ĐỒNG", "VNĐ", "VND", "VN"}:
        return "VND"
    m = re.search(r"\b([A-Z]{3})\b", text)
    return m.group(1) if m else None


# ------------------------------------------------------------------ schema + CSV

class SmitAccountIn(BaseModel):
    """Một dòng SMIT. Giá trị tiền nhận số hoặc chuỗi (SMIT hiển thị '1.234.567 ₫')."""
    model_config = ConfigDict(extra="ignore")

    account_id: Optional[Any] = None   # '123', 'act_123' hoặc 'Tên\n123'
    account: Optional[Any] = None      # cột 'Tài khoản' thô
    owner: Optional[Any] = None        # cột 'ID gốc' thô
    name: Optional[str] = None
    status_text: Optional[Any] = None
    balance: Optional[Any] = None
    spend: Optional[Any] = None
    spend_cap: Optional[Any] = None
    threshold: Optional[Any] = None
    daily_limit: Optional[Any] = None
    currency: Optional[str] = None
    bm_info: Optional[str] = None
    disable_reason: Optional[str] = None


_CSV_HEADERS = {
    "account": ("tai khoan", "account", "ten tai khoan"),
    "owner": ("id goc", "owner"),
    "account_id": ("account id", "ad account id", "id tai khoan", "act id", "id"),
    "status_text": ("trang thai", "status"),
    "balance": ("so du", "balance"),
    "spend": ("tong tieu", "tong chi tieu", "spend", "amount spent"),
    "spend_cap": ("gioi han chi tieu", "spend cap", "spend_cap"),
    "threshold": ("nguong", "threshold"),
    "daily_limit": ("limit", "limit ngay", "han muc ngay"),
    "currency": ("tien te", "currency"),
    "bm_info": ("duoc tao tu bm", "tao tu bm", "bm"),
    "disable_reason": ("ly do bi khoa", "ly do", "disable reason"),
    "name": ("ten", "name"),
}


def parse_csv(text: str) -> list[SmitAccountIn]:
    """Bảng copy từ SMIT / CSV export (tab, ';' hoặc ','; dòng đầu là tiêu đề) -> danh sách tài khoản."""
    if len(text.encode("utf-8", "ignore")) > MAX_CSV_BYTES:
        raise ValueError("CSV quá lớn (tối đa 2MB).")
    text = text.lstrip("﻿").strip("\r\n")
    if not text.strip():
        return []
    first = text.splitlines()[0]
    delim = max(("\t", ";", ","), key=first.count)
    rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    header = [_fold(h) for h in rows[0]]
    index: dict[str, int] = {}
    for field, names in _CSV_HEADERS.items():
        for i, h in enumerate(header):
            if h in names and field not in index:
                index[field] = i
    if not ({"account", "account_id", "owner"} & set(index)):
        raise ValueError("Không tìm thấy cột 'Tài khoản'/'ID' trong tiêu đề CSV.")
    out = []
    for row in rows[1:]:
        if not any(c.strip() for c in row):
            continue
        out.append(SmitAccountIn(**{f: (row[i].strip() if i < len(row) else None) for f, i in index.items()}))
    return out


def extract_account(item: SmitAccountIn) -> tuple[Optional[str], Optional[str]]:
    for candidate in (item.account_id, item.account, item.owner):
        account_id, name = split_account_text(candidate)
        if account_id:
            return account_id, (item.name or name or "").strip() or None
    return None, None


# ------------------------------------------------------------------ upsert

def _f(value: Decimal) -> float:
    return float(value)  # cột DB hiện hữu là Float; giá trị đã chuẩn hóa Decimal ROUND_HALF_UP


def sync_accounts(db: Session, items: list[SmitAccountIn], *, actor: str) -> dict[str, Any]:
    total = len(items)
    seen: dict[str, SmitAccountIn] = {}
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    duplicates = 0
    for idx, item in enumerate(items):
        account_id, _name = extract_account(item)
        if not account_id:
            skipped.append({"index": idx, "reason": "NO_ACCOUNT_ID"})
            continue
        if account_id in seen:
            duplicates += 1
        seen[account_id] = item  # dòng sau thắng
    rows = {a.act_id: a for a in db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.act_id.in_(list(seen))))} if seen else {}
    updated = 0
    unchanged = 0
    warnings: list[dict[str, Any]] = []
    for account_id, item in seen.items():
        acc = rows.get(account_id)
        if acc is None:
            skipped.append({"account_id": account_id, "reason": "NOT_IN_CRM"})
            continue
        try:
            with db.begin_nested():
                changed = _apply(acc, item, warnings, account_id)
            updated += 1 if changed else 0
            unchanged += 0 if changed else 1
        except Exception as exc:  # một dòng lỗi không làm hỏng cả lô
            errors.append({"account_id": account_id, "error": f"{type(exc).__name__}"})
    db.add(AuditLog(actor=actor, action="SMIT_SYNC", entity_type="synced_ad_accounts", entity_id="batch",
                    detail={"total": total, "updated": updated, "unchanged": unchanged, "skipped": len(skipped),
                            "errors": len(errors), "duplicates": duplicates}))
    db.commit()
    return {"total": total, "updated": updated, "created": 0, "unchanged": unchanged, "duplicates": duplicates,
            "skipped": len(skipped), "errors": len(errors), "skipped_items": skipped[:MAX_LISTED],
            "error_items": errors[:MAX_LISTED], "warnings": warnings[:MAX_LISTED],
            "note": "TK chưa có trong CRM bị bỏ qua (NOT_IN_CRM): cần gắn VIA/nguồn trước, không tự tạo."}


def _apply(acc: SyncedAdAccount, item: SmitAccountIn, warnings: list[dict[str, Any]], account_id: str) -> bool:
    before = (acc.status_dot, acc.account_status, acc.balance, acc.total_spend, acc.spend_cap, acc.threshold,
              acc.ad_trust_dsl, acc.currency, acc.disable_reason)
    currency = clean_currency(item.currency)
    if currency:
        acc.currency = currency
    if item.status_text is not None and str(item.status_text).strip():
        mapped = map_status(item.status_text)
        if mapped is None:
            warnings.append({"account_id": account_id, "field": "status", "value": str(item.status_text)[:60]})
        else:
            acc.account_status, acc.status_dot = mapped
    balance = parse_money(item.balance)
    if balance is not None:
        acc.balance = _f(balance)
    spend = parse_money(item.spend)
    if spend is not None:
        acc.total_spend = acc.amount_spent = _f(spend)
    cap = parse_money(item.spend_cap, unlimited_as_zero=True)
    if cap is not None:
        acc.spend_cap = _f(cap)
    threshold = parse_money(item.threshold)
    if threshold is not None:
        acc.threshold = acc.threshold_amount = _f(threshold)
    limit = parse_money(item.daily_limit, unlimited_as_zero=True)
    if limit is not None:
        acc.ad_trust_dsl = acc.hidden_limit = _f(limit)
    reason = (item.disable_reason or "").strip()
    if reason and reason.casefold() not in _EMPTY_TOKENS:
        acc.disable_reason = reason[:64]
    bm_id, bm_name = split_account_text(item.bm_info)
    if bm_id and not acc.owner_bm_id:  # chỉ điền khi CRM chưa có, không ghi đè
        acc.owner_bm_id, acc.owner_bm_name = bm_id, (bm_name or acc.owner_bm_name)
    after = (acc.status_dot, acc.account_status, acc.balance, acc.total_spend, acc.spend_cap, acc.threshold,
             acc.ad_trust_dsl, acc.currency, acc.disable_reason)
    return before != after
