"""D-133 giai đoạn 2: ghi các dòng Admin đã xác nhận từ Sheet khách sang Sheet nội bộ bằng `spreadsheets.batchUpdate`.

- Mặc định TẮT: cần APP_ENV=production và ADSOS_INTERNAL_SHEET_SYNC_WRITES_ENABLED=true (chỉ đổi bằng env).
- Mỗi tab một lệnh batchUpdate nguyên khối. Khóa theo source_id, dùng chung khóa với lượt đồng bộ đọc.
- Đọc lại cả hai Sheet trước khi ghi; số liệu khác màn hình Admin đã duyệt thì bỏ qua dòng đó.
- Không tự thử lại lệnh ghi: hết giờ/lỗi mạng/5xx là UNKNOWN, phải quét lại rồi mới ghi tiếp.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any, Callable
from urllib.parse import quote

import httpx
from sqlalchemy.orm import Session

from app.connectors.sheets import parse_spreadsheet_url
from app.core.config import settings
from app.models.finance import AuditLog
from app.models.sheet_reports import SheetReportSource
from app.services.customer_sheet_bill_sync import SHEETS_API, _dumps, _quote_tab
from app.services.customer_sheet_sync_plan import LAST_COL, build_requests
from app.services.customer_sheet_sync_preview import ADD, check_range, scan_customers
from app.services.sheet_report_store import source_lock

logger = logging.getLogger(__name__)
ADDED, UPDATED, SKIPPED, FAILED, UNKNOWN = "ADDED", "UPDATED", "SKIPPED", "FAILED", "UNKNOWN"
_FIELDS = "sheets(properties(sheetId,title,hidden,gridProperties(rowCount)),merges,data(startRow,startColumn,rowData.values(userEnteredValue,userEnteredFormat)))"
_SEEN = ("status", "customer_usd", "customer_vnd", "customer_rate", "internal_usd", "internal_vnd", "internal_rate")


def writes_enabled() -> bool:
    return settings.app_env == "production" and bool(settings.internal_sheet_sync_writes_enabled)


class InternalSheetError(Exception):
    def __init__(self, message: str, *, uncertain: bool = False) -> None:
        super().__init__(message)
        self.uncertain = uncertain


class InternalSheetClient:
    """REST tối thiểu cho Sheet nội bộ. Lệnh ghi không bao giờ tự thử lại."""

    def __init__(self, spreadsheet_id: str, timeout: float = 60.0) -> None:
        self._url = f"{SHEETS_API}/{spreadsheet_id}"
        self._timeout = timeout
        self._token: str | None = None

    def _request(self, method: str, url: str, *, write: bool = False, **kwargs: Any) -> dict[str, Any]:
        if not self._token:
            from app.services.spend_reconciliation import _get_google_write_token
            self._token = _get_google_write_token()
        if not self._token:
            raise InternalSheetError("Chưa cấu hình Service Account Google có quyền ghi Sheet nội bộ.")
        unsure = " Chưa chắc Google đã ghi hay chưa, hãy quét lại trước khi ghi tiếp." if write else ""
        try:
            with httpx.Client(timeout=self._timeout) as http:
                response = http.request(method, url, headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"}, **kwargs)
        except httpx.HTTPError as exc:
            what = "Google Sheets không phản hồi kịp." if isinstance(exc, httpx.TimeoutException) else "Mất kết nối tới Google Sheets."
            raise InternalSheetError(what + unsure, uncertain=write) from None
        if response.status_code >= 500:
            raise InternalSheetError(f"Google Sheets lỗi {response.status_code}." + unsure, uncertain=write)
        if response.status_code >= 400:
            reason = {403: "Google từ chối quyền ghi (403): cần cấp quyền Người chỉnh sửa cho Service Account.",
                      429: "Google báo vượt giới hạn lượt gọi (429), chờ vài phút rồi quét lại."}
            try:
                detail = str(response.json()["error"]["message"])[:300]  # vd. "Invalid requests[3].insertRange: ..."
            except (ValueError, KeyError, TypeError):
                detail = "không có chi tiết"
            raise InternalSheetError(reason.get(response.status_code, f"Google Sheets từ chối yêu cầu ({response.status_code}: {detail}).") + " Chưa ghi gì ở tab này.")
        return response.json()

    def read_tab(self, title: str, rows: int) -> dict[str, Any]:
        """A:I của một tab: giá trị nhập, định dạng, vùng gộp. Không đọc J trở đi."""
        data = self._request("GET", self._url, params={"ranges": f"{_quote_tab(title)}!A1:I{max(rows, 1)}", "fields": _FIELDS})
        return data["sheets"][0]

    def batch_update(self, requests: list[dict[str, Any]]) -> None:
        self._request("POST", f"{self._url}:batchUpdate", write=True, content=_dumps({"requests": requests}))


def _plain(value: Any) -> str:
    return format(Decimal(str(value)).normalize(), "f") if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) else str(value)


def _scanned_state(detail: dict[str, Any]) -> tuple[dict[tuple[int, int], str], set[tuple[int, ...]]]:
    cells: dict[tuple[int, int], str] = {}
    offset = int(detail.get("start_row") or 0)
    for r, row in enumerate(detail["rows"]):
        for c, value in enumerate(row[:LAST_COL]):
            entered = detail["cells"][r][c].get("formula") or value
            if entered not in (None, ""):
                cells[(r + offset + 1, c)] = _plain(entered)
    return cells, {(m["start_row"], m["end_row"], m["start_col"], m["end_col"]) for m in detail["merges"] if m["start_col"] < LAST_COL}


def _current_state(sheet: dict[str, Any]) -> tuple[dict[tuple[int, int], str], set[tuple[int, ...]], dict[int, dict[str, Any]]]:
    data = (sheet.get("data") or [{}])[0]
    cells: dict[tuple[int, int], str] = {}
    formats: dict[int, dict[str, Any]] = {}
    for r, row in enumerate(data.get("rowData") or [], int(data.get("startRow") or 0) + 1):
        for c, cell in enumerate((row.get("values") or [])[:LAST_COL]):
            entered = next(iter((cell.get("userEnteredValue") or {}).values()), None)
            if entered not in (None, ""):
                cells[(r, c)] = _plain(entered)
            if c == 0 and cell.get("userEnteredFormat"):
                formats[r] = cell["userEnteredFormat"]
    merges = {(m.get("startRowIndex", 0), m.get("endRowIndex", 0), m.get("startColumnIndex", 0), m.get("endColumnIndex", 0))
              for m in sheet.get("merges") or [] if m.get("startColumnIndex", 0) < LAST_COL}
    return cells, merges, formats


def _write_customer(client: Any, scan: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """Ghi mọi dòng của một khách trong một batchUpdate. Raise ValueError/InternalSheetError khi không ghi."""
    layout = scan["layout"]
    sheet = client.read_tab(scan["title"], layout.grid_rows)
    props = sheet.get("properties") or {}
    if props.get("sheetId", 0) != scan["sheet_id"] or props.get("hidden"):
        raise ValueError("Tab nội bộ vừa bị ẩn hoặc đổi tên, chưa ghi gì.")
    cells, merges, formats = _current_state(sheet)
    if (cells, merges) != _scanned_state(scan["detail"]):
        raise ValueError("Tab nội bộ vừa có người sửa trong lúc chuẩn bị ghi, chưa ghi gì. Hãy quét lại.")
    layout.grid_rows = int((props.get("gridProperties") or {}).get("rowCount") or layout.grid_rows)
    source = scan["customer_rows"]
    client.batch_update(build_requests(
        layout, scan["sheet_id"], [source[i["customer_row"]] for i in items if i["status"] == ADD],
        [(source[i["customer_row"]], scan["internal_rows"][i["internal_row"]]) for i in items if i["status"] != ADD], formats,
    ))


def execute_customer_sheet_sync(
    session: Session, source: SheetReportSource, *, date_from: date, date_to: date, selected: list[dict[str, Any]], actor: str,
    client_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Raise SyncBusy khi nguồn đang bận; ValueError khi yêu cầu sai; PermissionError khi cờ ghi tắt."""
    if not writes_enabled():
        raise PermissionError("Ghi thật lên Sheet nội bộ đang tắt.")
    check_range(source, date_from, date_to)
    wanted: dict[int, dict[tuple[str, str], dict[str, Any]]] = defaultdict(dict)
    for item in selected:
        key = (item["date"], item["ad_account_id"])
        if not date_from.isoformat() <= item["date"] <= date_to.isoformat():
            raise ValueError("Có dòng nằm ngoài khoảng ngày đã quét.")
        if key in wanted[item["customer_id"]]:
            raise ValueError("Danh sách ghi có dòng bị lặp.")
        wanted[item["customer_id"]][key] = item

    results: list[dict[str, Any]] = []

    def record(customer_id: int, items: list[dict[str, Any]], result: str | None, message: str | None = None, **extra: Any) -> None:
        results.extend({"customer_id": customer_id, "date": i["date"], "ad_account_id": i["ad_account_id"], "message": message,
                        "result": result or (ADDED if i["status"] == ADD else UPDATED), **extra} for i in items)

    def audit(action: str, detail: dict[str, Any]) -> None:
        session.add(AuditLog(actor=actor, action=action, entity_type="sheet_report_source", entity_id=str(source.id),
                             detail={"source_id": source.id, "period": source.period, "date_from": date_from.isoformat(),
                                     "date_to": date_to.isoformat(), **detail}))
        session.commit()

    def summary() -> dict[str, int]:
        return {name.lower(): sum(r["result"] == name for r in results) for name in (ADDED, UPDATED, SKIPPED, FAILED, UNKNOWN)}

    with source_lock(session, source.id):
        client = (client_factory or InternalSheetClient)(parse_spreadsheet_url(source.spreadsheet_id))
        # Lưu vết trước khi ghi: nếu tiến trình chết giữa chừng vẫn biết ai đã bắt đầu ghi những dòng nào.
        audit("CUSTOMER_SHEET_SYNC_STARTED", {"rows": [{k: i[k] for k in ("customer_id", "date", "ad_account_id", "status")} for i in selected]})
        try:
            for scan in scan_customers(session, source, date_from, date_to, list(wanted)):
                customer = scan["customer"]
                pending = wanted.pop(customer.id)
                extra = {"name": customer.name, "tab": scan["title"]}
                fresh = {(i["date"], i["ad_account_id"]): i for i in scan["items"]}
                failure = next((i["message"] for i in scan["items"] if i["date"] is None and i["customer_row"] is None and i["internal_row"] is None), None)
                ready = []
                for key, seen in pending.items():
                    now = fresh.get(key)
                    if failure or now is None or any(now[k] != seen[k] for k in _SEEN):
                        record(customer.id, [seen], SKIPPED, failure or "Số liệu trên Sheet đã đổi sau lần quét, hãy quét lại.", **extra)
                    elif now["blocked"]:
                        record(customer.id, [seen], SKIPPED, now["blocked"], **extra)
                    else:
                        ready.append(now)
                if not ready:
                    continue
                try:
                    _write_customer(client, scan, ready)
                    record(customer.id, ready, None, **extra)
                except ValueError as exc:
                    record(customer.id, ready, SKIPPED, str(exc), **extra)
                except InternalSheetError as exc:
                    record(customer.id, ready, UNKNOWN if exc.uncertain else FAILED, str(exc), **extra)
                except Exception as exc:  # noqa: BLE001 - lỗi một tab không chặn tab khác
                    logger.warning("Ghi Sheet nội bộ lỗi (khách %s): %s", customer.id, type(exc).__name__)
                    record(customer.id, ready, UNKNOWN, "Lỗi không xác định khi ghi tab này. Hãy quét lại trước khi ghi tiếp.", **extra)
            for customer_id, pending in wanted.items():
                record(customer_id, list(pending.values()), SKIPPED, "Khách không còn liên kết hoặc đang tạm dừng báo cáo.", name=None, tab=None)
        finally:
            audit("CUSTOMER_SHEET_SYNC_FINISHED", {"summary": summary(), "rows": results, "completed": len(results) == len(selected)})
    return {"summary": summary(), "results": results}
