"""D-112: ghi 1 dòng ngân sách nhận được (bill AI đã duyệt) lên **Sheet khách xem** (Customer.public_sheet_url).

Quy tắc cứng:
- CHỈ ghi `public_sheet_url`. Không bao giờ ghi `internal_sheet_url` (từ chối nếu hai link trùng tab).
- Chỉ ghi khi APP_ENV=production và ADSOS_CUSTOMER_SHEETS_WRITES_ENABLED=true (cờ chỉ đổi bằng env); ngoài ra SKIPPED.
- Tiền/tỉ giá dùng Decimal; số gửi lên Google là số JSON chính xác, không qua float.
- Không ghi đè ô đã có dữ liệu/công thức; không ghi mù khi không thấy tiêu đề USDT/Tỉ giá.
- Gọi SAU khi DB đã commit duyệt bill: lỗi Google chỉ đổi sheet_sync_status, không mất trạng thái duyệt.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from app.connectors.sheets import parse_spreadsheet_url
from app.core.config import settings
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.telegram import TopupSubmission
from app.services.teams import _extract_month_match, _pick_best_tab_for_customer

logger = logging.getLogger(__name__)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
HEADER_SCAN_RANGE = "A1:P10"
MAX_DATA_ROWS = 1000
_GID_RE = re.compile(r"[#&?]gid=(\d+)")
_TAB_MONTH_RE = re.compile(r"(?<![a-z0-9])t0?(\d{1,2})(?:/(\d{2,4}))?(?![0-9])", re.IGNORECASE)
_MULTIPLY_RE = re.compile(r"^=\s*\$?J\$?\d+\s*\*\s*\$?L\$?\d+\s*$", re.IGNORECASE)
_NUM_MARK = "__ADSOS_NUM__"


class SheetSyncError(Exception):
    """Lỗi có thông điệp tiếng Việt hiển thị cho Admin; status='FAILED' (hoặc 'SKIPPED')."""

    def __init__(self, message: str, status: str = "FAILED") -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFD", re.sub(r"\s+", " ", str(value or "").strip()).casefold())
    return "".join(ch for ch in text if not unicodedata.combining(ch)).replace("đ", "d")  # 'Tỉ giá' ≈ 'ti gia'


def _dumps(payload: dict[str, Any]) -> str:
    """JSON với Decimal thành số thuần (không qua float)."""
    def _default(obj: Any) -> str:
        if isinstance(obj, Decimal):
            return f"{_NUM_MARK}{format(obj, 'f')}"
        raise TypeError(type(obj).__name__)
    return re.sub(rf'"{_NUM_MARK}(-?\d+(?:\.\d+)?)"', r"\1", json.dumps(payload, default=_default))


def _http_error(status: int) -> SheetSyncError:
    if status == 403:
        return SheetSyncError("Google từ chối quyền ghi (403). Hãy chia sẻ file Sheet khách xem cho email Service Account "
                              "với quyền Người chỉnh sửa (Editor), rồi bấm Ghi lại Sheet.")
    if status == 404:
        return SheetSyncError("Không tìm thấy Sheet khách xem trên Google (404). Kiểm tra lại link Sheet của khách.")
    if status in (429, 500, 502, 503, 504):
        return SheetSyncError(f"Google Sheets đang quá tải hoặc tạm lỗi ({status}). Chờ ít phút rồi bấm Ghi lại Sheet.")
    return SheetSyncError(f"Google Sheets trả lỗi {status}. Bill đã duyệt; thử Ghi lại Sheet sau.")


class GoogleSheetsClient:
    """Client REST tối thiểu: liệt kê tab, đọc giá trị (công thức), ghi batch. Token Service Account (scope spreadsheets)."""

    def __init__(self, token: Optional[str] = None, timeout: float = 20.0) -> None:
        self._token = token
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        if not self._token:
            from app.services.spend_reconciliation import _get_google_write_token
            self._token = _get_google_write_token()
        if not self._token:
            raise SheetSyncError("Chưa cấu hình Service Account Google có quyền ghi Sheets (ADSOS_GOOGLE_SERVICE_ACCOUNT_FILE).")
        return {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}

    def _request(self, method: str, url: str, *, retries: int = 0, **kwargs: Any) -> dict[str, Any]:
        headers = self._headers()
        for attempt in range(retries + 1):
            try:
                with httpx.Client(timeout=self._timeout) as http:
                    resp = http.request(method, url, headers=headers, **kwargs)
            except httpx.TimeoutException:
                raise SheetSyncError("Google Sheets không phản hồi kịp (timeout). Bill đã duyệt; bấm Ghi lại Sheet sau.") from None
            except httpx.HTTPError:
                raise SheetSyncError("Không kết nối được Google Sheets. Bill đã duyệt; bấm Ghi lại Sheet sau.") from None
            if resp.status_code in (429, 503) and attempt < retries:
                continue
            if resp.status_code >= 400:
                raise _http_error(resp.status_code)
            return resp.json()
        raise _http_error(503)

    def list_tabs(self, spreadsheet_id: str) -> list[dict[str, Any]]:
        data = self._request("GET", f"{SHEETS_API}/{spreadsheet_id}", retries=1,
                             params={"fields": "sheets.properties(sheetId,title,hidden)"})
        return [{"sheet_id": p.get("sheetId"), "title": p.get("title") or "", "hidden": bool(p.get("hidden"))}
                for p in (s.get("properties") or {} for s in data.get("sheets") or [])]

    def get_values(self, spreadsheet_id: str, a1_range: str) -> list[list[Any]]:
        """Đọc với valueRenderOption=FORMULA để thấy công thức hiện có."""
        data = self._request("GET", f"{SHEETS_API}/{spreadsheet_id}/values/{quote(a1_range, safe='')}", retries=1,
                             params={"valueRenderOption": "FORMULA"})
        return data.get("values") or []

    def batch_update(self, spreadsheet_id: str, updates: list[dict[str, Any]]) -> None:
        body = _dumps({"valueInputOption": "USER_ENTERED", "data": updates})
        self._request("POST", f"{SHEETS_API}/{spreadsheet_id}/values:batchUpdate", content=body)


def _quote_tab(title: str) -> str:
    return "'" + title.replace("'", "''") + "'"


def _col_letter(idx: int) -> str:
    out = ""
    idx += 1
    while idx:
        idx, rem = divmod(idx - 1, 26)
        out = chr(65 + rem) + out
    return out


def _gid_of(url: Optional[str]) -> Optional[int]:
    match = _GID_RE.search(url or "")
    return int(match.group(1)) if match else None


def _tab_month(title: str) -> Optional[tuple[int, Optional[int]]]:
    match = _TAB_MONTH_RE.search(title or "")
    if not match:
        return None
    month = int(match.group(1))
    if not 1 <= month <= 12:
        return None
    year = match.group(2)
    return month, (int(year) + 2000 if year and len(year) == 2 else int(year) if year else None)


def pick_month_tab(tabs: list[dict[str, Any]], customer_name: str, month: int, year: int,
                   url_gid: Optional[int]) -> Optional[dict[str, Any]]:
    """Tab đúng tháng (ưu tiên tab trong link / khớp tên khách) → tab trong link → tab tốt nhất theo tên khách."""
    visible = [t for t in tabs if not t.get("hidden")]
    exact = []
    for tab in visible:
        info = _tab_month(tab["title"])
        if info and info[0] == month and info[1] in (None, year):
            exact.append(tab)
    by_gid = next((t for t in visible if url_gid is not None and t["sheet_id"] == url_gid), None)
    if by_gid is not None and by_gid in exact:
        return by_gid
    named = [t for t in exact if _extract_month_match(t["title"], customer_name) is not None]
    if named:
        return named[0]
    if exact:
        return exact[0]
    if by_gid is not None:
        return by_gid
    return _pick_best_tab_for_customer(visible, customer_name, month)


def find_header(rows: list[list[Any]]) -> tuple[int, int]:
    """Trả (số dòng tiêu đề 1-based, cột USDT 0-based). Cột VNĐ ở giữa USDT và Tỉ giá (J,K,L)."""
    for r_idx, row in enumerate(rows[:10]):
        cells = [_norm(c) for c in row]
        if "usdt" in cells and any(c in ("ti gia", "ty gia") for c in cells):
            usdt = cells.index("usdt")
            rate = next(i for i, c in enumerate(cells) if c in ("ti gia", "ty gia"))
            if rate == usdt + 2:
                return r_idx + 1, usdt
    raise SheetSyncError("Không thấy dòng tiêu đề chuẩn (cột USDT · VNĐ · Tỉ giá liền nhau) ở 10 dòng đầu của tab. "
                         "Chưa ghi gì lên Sheet; hãy kiểm tra cấu trúc tab hoặc nhập tay.")


def _cell(row: list[Any], idx: int) -> str:
    return str(row[idx]).strip() if idx < len(row) and row[idx] is not None else ""


def find_target_row(data: list[list[Any]], first_row: int, *, usdt_bill: bool) -> int:
    """Dòng đầu tiên còn trống. Bill USDT: J,L trống và K trống hoặc đã là công thức mẫu; bill VND: J,K,L trống."""
    for offset, row in enumerate(data):
        j, k, rate = _cell(row, 0), _cell(row, 1), _cell(row, 2)
        if j or rate:
            continue
        if not k or (usdt_bill and k.startswith("=")):
            return first_row + offset
    return first_row + len(data)


def plan_writes(sub: TopupSubmission, tab: str, col: int, row: int, prev_k: str, cur_k: str) -> list[dict[str, Any]]:
    j, k, rate = (_col_letter(col + i) for i in range(3))
    t = _quote_tab(tab)
    if sub.currency == "USDT":
        updates = [{"range": f"{t}!{j}{row}", "values": [[Decimal(sub.amount)]]},
                   {"range": f"{t}!{rate}{row}", "values": [[Decimal(sub.exchange_rate)]]}]
        if not cur_k:  # K đã có công thức thì giữ nguyên
            value: Any = f"={j}{row}*{rate}{row}" if _MULTIPLY_RE.match(prev_k) else Decimal(sub.converted_vnd_amount)
            updates.append({"range": f"{t}!{k}{row}", "values": [[value]]})
        return updates
    return [{"range": f"{t}!{k}{row}", "values": [[Decimal(sub.amount)]]}]


def _writes_enabled() -> bool:
    return settings.app_env == "production" and bool(settings.customer_sheets_writes_enabled)


def _mark(db: Session, sub: TopupSubmission, status: str, *, actor: str, error: Optional[str] = None,
          tab: Optional[str] = None, row: Optional[int] = None) -> None:
    sub.sheet_sync_status = status
    sub.sheet_sync_error = (error or "")[:1000] or None
    if status == "SYNCED":
        sub.sheet_tab_name, sub.sheet_row, sub.sheet_synced_at = tab, row, datetime.now(timezone.utc)
    db.add(AuditLog(actor=actor, action=f"TOPUP_BILL_SHEET_{status}", entity_type="topup_submission", entity_id=str(sub.id),
                    detail={"tab": tab, "row": row, "error": error, "currency": sub.currency, "amount": str(sub.amount),
                            "exchange_rate": str(sub.exchange_rate) if sub.exchange_rate is not None else None}))


def sync_bill_to_customer_sheet(db: Session, sub: TopupSubmission, *, actor: str,
                                client: Optional[GoogleSheetsClient] = None) -> dict[str, Any]:
    """Ghi bill APPROVED lên Sheet khách xem. Không raise: mọi lỗi → sheet_sync_status FAILED/SKIPPED. Caller commit."""
    if sub.status != "APPROVED":
        return {"ok": False, "status": sub.sheet_sync_status, "message": "Chỉ ghi Sheet cho bill đã duyệt."}
    if sub.sheet_sync_status == "SYNCED":  # idempotent: không ghi dòng thứ hai
        return {"ok": True, "status": "SYNCED", "already": True, "tab": sub.sheet_tab_name, "row": sub.sheet_row,
                "message": "Bill này đã được ghi lên Sheet trước đó."}
    try:
        tab, row = _do_sync(db, sub, client)
    except SheetSyncError as exc:
        _mark(db, sub, exc.status, actor=actor, error=exc.message)
        return {"ok": False, "status": exc.status, "message": exc.message}
    except Exception:  # lỗi không lường trước: giữ bill đã duyệt, báo FAILED
        logger.exception("Ghi Sheet khách xem lỗi không lường trước (bill #%s)", sub.id)
        msg = "Lỗi không xác định khi ghi Sheet. Bill đã duyệt; bấm Ghi lại Sheet hoặc báo kỹ thuật."
        _mark(db, sub, "FAILED", actor=actor, error=msg)
        return {"ok": False, "status": "FAILED", "message": msg}
    _mark(db, sub, "SYNCED", actor=actor, tab=tab, row=row)
    return {"ok": True, "status": "SYNCED", "tab": tab, "row": row, "message": f"Đã ghi Sheet (Tab {tab} · Dòng {row})."}


def _do_sync(db: Session, sub: TopupSubmission, client: Optional[GoogleSheetsClient]) -> tuple[str, int]:
    customer = db.get(Customer, sub.customer_id) if sub.customer_id else None
    if customer is None:
        raise SheetSyncError("Bill chưa gắn khách hàng nên không biết ghi Sheet nào.")
    url = (customer.public_sheet_url or "").strip()
    if not url:
        raise SheetSyncError(f"Khách {customer.name} chưa có link Sheet khách xem. Gắn link rồi bấm Ghi lại Sheet.")
    if sub.currency not in ("VND", "USDT"):
        raise SheetSyncError(f"Bill {sub.currency} chưa có quy tắc ghi Sheet; vui lòng nhập tay.", "SKIPPED")
    if sub.currency == "USDT" and (sub.exchange_rate is None or sub.converted_vnd_amount is None):
        raise SheetSyncError("Bill USDT chưa có tỉ giá nên chưa ghi Sheet. Nhập tỉ giá rồi bấm Ghi lại Sheet.", "SKIPPED")
    if not _writes_enabled():
        raise SheetSyncError("Môi trường hiện tại không bật ghi Sheet thật (cần APP_ENV=production và "
                             "ADSOS_CUSTOMER_SHEETS_WRITES_ENABLED=true). Chưa ghi gì.", "SKIPPED")
    try:
        spreadsheet_id = parse_spreadsheet_url(url)
    except ValueError:
        raise SheetSyncError("Link Sheet khách xem không hợp lệ.") from None
    client = client or GoogleSheetsClient()
    tabs = client.list_tabs(spreadsheet_id)
    when = (sub.reviewed_at or datetime.now(timezone.utc))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    when_vn = when.astimezone(VN_TZ)
    tab = pick_month_tab(tabs, customer.name, when_vn.month, when_vn.year, _gid_of(url))
    if tab is None:
        raise SheetSyncError(f"Không tìm thấy tab tháng {when_vn.month}/{when_vn.year} trên Sheet khách xem.")
    _refuse_internal(customer, spreadsheet_id, tab)
    title = tab["title"]
    header_row, usdt_col = find_header(client.get_values(spreadsheet_id, f"{_quote_tab(title)}!{HEADER_SCAN_RANGE}"))
    first = header_row + 1
    j, rate = _col_letter(usdt_col), _col_letter(usdt_col + 2)
    data = client.get_values(spreadsheet_id, f"{_quote_tab(title)}!{j}{first}:{rate}{first + MAX_DATA_ROWS - 1}")
    row = find_target_row(data, first, usdt_bill=sub.currency == "USDT")
    idx = row - first
    prev_k = _cell(data[idx - 1], 1) if 0 < idx <= len(data) else ""
    cur_k = _cell(data[idx], 1) if idx < len(data) else ""
    client.batch_update(spreadsheet_id, plan_writes(sub, title, usdt_col, row, prev_k, cur_k))
    return title, row


def _refuse_internal(customer: Customer, spreadsheet_id: str, tab: dict[str, Any]) -> None:
    internal = (customer.internal_sheet_url or "").strip()
    if not internal:
        return
    try:
        internal_id = parse_spreadsheet_url(internal)
    except ValueError:
        return
    internal_gid = _gid_of(internal)
    if internal_id == spreadsheet_id and (internal_gid is None or internal_gid == tab["sheet_id"]):
        raise SheetSyncError("Link Sheet khách xem đang trùng Sheet nội bộ nên bị chặn. Chỉ được ghi Sheet khách xem; "
                             "kiểm tra lại link của khách.")
