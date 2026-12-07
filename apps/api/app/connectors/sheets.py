"""Google Sheets API v4 connector — S6, chuẩn D-024/D-028.

Nguyên tắc bất biến:
- CHỈ ĐỌC: connector KHÔNG định nghĩa method ghi nào (values.update/batchUpdate
  vắng mặt chủ ý); test introspection chặn việc thêm method ghi.
- Spreadsheet ID + access token từ biến môi trường; không hardcode, không log token
  (repr không chứa secret).
- Chưa có token hoặc spreadsheet id → mode mock (fixture workbook), phục vụ kiểm thử S6.
- Live gọi REST chính thức Sheets API v4, GET only; access token do service account
  cấp (staging sẽ thiết lập khi chủ dự án cung cấp bảng hiện hành — Q-007/Q-009).
- Cấu trúc bảng đang vận hành là bất biến; module này không sửa/định dạng lại.
"""

from __future__ import annotations

import os
import re
import hashlib
import json
import math
import random
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.core.google_service_account import ServiceAccountConfigError, load_service_account_info

SPREADSHEET_ID_ENV = "ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID"
ACCESS_TOKEN_ENV = "ADSOS_GOOGLE_SHEETS_ACCESS_TOKEN"
SERVICE_ACCOUNT_FILE_ENV = "ADSOS_GOOGLE_SERVICE_ACCOUNT_FILE"
SERVICE_ACCOUNT_JSON_ENV = "ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON"
GOOGLE_APP_CREDENTIALS_ENV = "GOOGLE_APPLICATION_CREDENTIALS"  # chuẩn Google (đường dẫn JSON)
SHEETS_READONLY_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"

_SHEETS_API_BASE = "https://sheets.googleapis.com/v4/spreadsheets"

_SPREADSHEET_URL_RE = re.compile(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]{20,})")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{20,}$")

_GRID_FIELDS = (
    "sheets.properties(title,sheetId,gridProperties(rowCount,columnCount)),"
    "properties(locale),"
    "sheets.data.startRow,sheets.data.startColumn,"
    "sheets.data.rowData.values(userEnteredValue,effectiveValue,formattedValue,"
    "effectiveFormat.numberFormat,effectiveFormat.backgroundColor,"
    "effectiveFormat.backgroundColorStyle,note),"
    "sheets.merges"
)
_A_TO_L_SHEETS = frozenset({"pedri", "lock", "tommy", "hunter"})
_READ_COLUMN_LIMIT = 12


def _read_range(sheet_title: str) -> str:
    if sheet_title.strip().casefold() not in _A_TO_L_SHEETS:
        return sheet_title
    escaped_title = sheet_title.replace("'", "''")
    return f"'{escaped_title}'!A:L"


def _restricted_to_a_to_l(sheet_title: str) -> bool:
    return sheet_title.strip().casefold() in _A_TO_L_SHEETS


def service_account_configured() -> bool:
    """Đã cấu hình service account Google qua env chưa (KHÔNG đọc file tại đây — lazy)."""
    return bool(
        os.environ.get(SERVICE_ACCOUNT_FILE_ENV, "")
        or os.environ.get(SERVICE_ACCOUNT_JSON_ENV, "")
        or os.environ.get(GOOGLE_APP_CREDENTIALS_ENV, "")
    )


class _ServiceAccountTokenProvider:
    """Token bearer từ Google service account (google-auth) — tự làm mới khi hết hạn.

    Scope cố định `spreadsheets.readonly`; service account được share bảng với
    quyền Viewer. KHÔNG log nội dung credentials/token; key JSON nằm ngoài repo.
    """

    def __init__(self) -> None:
        self._credentials: Any = None
        self._last_config: tuple[str, str, str] | None = None
        self._lock = threading.Lock()

    def _current_config(self) -> tuple[str, str, str]:
        return (
            os.environ.get(SERVICE_ACCOUNT_FILE_ENV, ""),
            os.environ.get(SERVICE_ACCOUNT_JSON_ENV, ""),
            os.environ.get(GOOGLE_APP_CREDENTIALS_ENV, ""),
        )

    def _load(self) -> Any:
        from google.oauth2 import service_account

        scopes = [SHEETS_READONLY_SCOPE]
        try:
            info = load_service_account_info(*self._current_config())
        except ServiceAccountConfigError as exc:
            raise SheetsAuthError(str(exc)) from None
        if info is None:
            raise SheetsAuthError("Chưa cấu hình service account Google qua biến môi trường")
        try:
            return service_account.Credentials.from_service_account_info(info, scopes=scopes)
        except Exception as exc:  # noqa: BLE001 — không lộ nội dung file key
            raise SheetsAuthError(
                f"Service account JSON không đọc được ({type(exc).__name__}) — kiểm tra env "
                f"{SERVICE_ACCOUNT_FILE_ENV}/{SERVICE_ACCOUNT_JSON_ENV} và quyền Viewer"
            ) from None

    def bearer_token(self) -> str:
        with self._lock:
            # Env có thể đổi giữa các lần gọi (đổi key ngoài repo / test):
            # cấu hình khác cache cũ → bỏ credentials cache (không log nội dung).
            key = self._current_config()
            if self._credentials is not None and key != self._last_config:
                self._credentials = None
            if self._credentials is None:
                self._credentials = self._load()
                self._last_config = key
            if not self._credentials.valid:
                try:
                    from google.auth.transport.requests import Request

                    self._credentials.refresh(Request())
                except Exception as exc:  # noqa: BLE001 — không log chi tiết token
                    self._credentials = None
                    raise SheetsAuthError(
                        f"Làm mới token service account thất bại ({type(exc).__name__}) — kiểm tra quyền Viewer của service account trên bảng"
                    ) from None
            return str(self._credentials.token)


_SA_PROVIDER = _ServiceAccountTokenProvider()


def parse_spreadsheet_url(value: str) -> str:
    """Nhận Spreadsheet URL hoặc Spreadsheet ID → trả về Spreadsheet ID.

    Hỗ trợ:
    - https://docs.google.com/spreadsheets/d/<ID>/edit#gid=0
    - https://docs.google.com/spreadsheets/d/<ID>
    - Chuỗi ID trần (<ID>).
    """
    text = (value or "").strip()
    if not text:
        raise ValueError("Spreadsheet URL/ID trống")
    match = _SPREADSHEET_URL_RE.search(text)
    if match:
        return match.group(1)
    if _ID_RE.fullmatch(text):
        return text
    raise ValueError("Không đọc được Spreadsheet ID từ URL/ID đã nhập")


def _workbook_locale(payload: dict[str, Any]) -> Optional[str]:
    props = payload.get("properties") or {}
    return props.get("locale")


def _cell_color(cell: dict[str, Any]) -> Optional[dict[str, float]]:
    fmt = cell.get("effectiveFormat") or {}
    color = fmt.get("backgroundColor")
    if color is None:
        style = fmt.get("backgroundColorStyle") or {}
        color = style.get("rgbColor")
    if not isinstance(color, dict):
        return None
    return {k: float(color.get(k) or 0.0) for k in ("red", "green", "blue")}


def _cell_value(cell: dict[str, Any]) -> Any:
    effective = cell.get("effectiveValue") or {}
    for key in ("numberValue", "stringValue", "boolValue"):
        if key in effective:
            return effective[key]
    return None


_READ_BATCH_CACHE: ContextVar[dict | None] = ContextVar("sheets_read_batch_cache", default=None)


@contextmanager
def sheets_read_batch():
    """Memoize identical reads/errors only for this batch, including fresh connectors."""
    if _READ_BATCH_CACHE.get() is not None:
        yield
        return
    token = _READ_BATCH_CACHE.set({})
    try:
        yield
    finally:
        _READ_BATCH_CACHE.reset(token)


class SheetsAPIError(Exception):
    """Lỗi từ Google Sheets API hoặc cấu hình connector."""

    def __init__(self, message: str, *, status_code: Optional[int] = None) -> None:
        super().__init__(f"{status_code} {message}" if status_code is not None else message)
        self.status_code = status_code


class SheetsAuthError(SheetsAPIError):
    """Token hết hạn / không đủ quyền — cần service account/reader mới, KHÔNG fallback mock."""


def _response_error(response: httpx.Response) -> SheetsAPIError:
    status = response.status_code
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    reasons = {item.get("reason") for item in (error.get("errors") or [])
               if isinstance(item, dict) and isinstance(item.get("reason"), str)} if isinstance(error, dict) else set()
    if isinstance(error, dict):
        reasons.update(item.get("reason") for item in (error.get("details") or [])
                       if isinstance(item, dict) and isinstance(item.get("reason"), str))
        if isinstance(error.get("status"), str):
            reasons.add(error["status"])
    if status == 429 or (status == 403 and reasons.intersection({
        "rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "dailyLimitExceeded", "RATE_LIMIT_EXCEEDED", "QUOTA_EXCEEDED", "RESOURCE_EXHAUSTED",
    })):
        return SheetsAPIError("vượt giới hạn lượt đọc/quota Google Sheets API; hãy thử lại sau.", status_code=status)
    if status == 403 and reasons.intersection({"accessNotConfigured", "SERVICE_DISABLED"}):
        return SheetsAPIError("Google Sheets API chưa được bật cho project của Service Account.", status_code=status)
    if status in (401, 403):
        message = ("Google Sheets API xác thực lỗi: token hết hạn hoặc không hợp lệ."
                   if status == 401 else "thiếu quyền Service Account/token để đọc Google Sheet; cần share file với quyền Reader.")
        return SheetsAuthError(message, status_code=status)
    messages = {400: "yêu cầu Google Sheets không hợp lệ (kiểm tra range hoặc cấu hình tab).",
                404: "không tìm thấy file/tab Google Sheet; kiểm tra lại link, ID và quyền truy cập.",
                500: "Google Sheets API gặp lỗi máy chủ.",
                503: "dịch vụ Google Sheets API tạm thời không khả dụng."}
    return SheetsAPIError(messages.get(status, "Google Sheets API trả lỗi."), status_code=status)


def _retry_after_seconds(response: httpx.Response) -> float | None:
    raw = (getattr(response, "headers", None) or {}).get("Retry-After")
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(raw).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


# --- Quota: Google Sheets API giới hạn ~60 lượt đọc/phút/người dùng (một Service Account = một người dùng). ---
_MAX_ATTEMPTS = 6                 # 1 lần gọi + tối đa 5 lần thử lại khi gặp 429
_BACKOFF_BASE_SECONDS = 2.0       # 2s, 4s, 8s, 16s, 20s (+ jitter) → đủ trôi qua phần lớn cửa sổ quota 1 phút
_BACKOFF_CAP_SECONDS = 20.0
_RETRY_AFTER_CAP_SECONDS = 65.0   # tôn trọng Retry-After nhưng không treo vô hạn
_RETRY_BUDGET_SECONDS = 75.0      # tổng thời gian tối đa dành cho thử lại khi caller không đặt deadline
_MIN_REQUEST_INTERVAL_SECONDS = 0.25  # giãn cách giữa hai request ra Google (toàn tiến trình)
DETAIL_PREFETCH_CHUNK = 10        # số tab/lần gọi spreadsheets.get gộp (kèm lưới ô nên chia chunk nhỏ)


class _RequestGate:
    """Giãn cách request và chia sẻ "cooldown" sau 429 cho mọi luồng trong tiến trình.

    Cron, dashboard và đối soát tháng cùng dùng một quota Service Account: khi một luồng
    bị 429 thì các luồng khác chờ hết cooldown thay vì bắn thêm request vào đúng lúc quá tải.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.min_interval = _MIN_REQUEST_INTERVAL_SECONDS
        self._next_slot = 0.0
        self._cooldown_until = 0.0

    def reset(self, *, min_interval: float = _MIN_REQUEST_INTERVAL_SECONDS) -> None:
        with self._lock:
            self.min_interval = min_interval
            self._next_slot = 0.0
            self._cooldown_until = 0.0

    def wait_turn(self, deadline: float, *, honor_cooldown: bool = True) -> None:
        """Chờ tới lượt gửi (không vượt deadline). `honor_cooldown=False` cho lần thử lại: tự nó đã chờ."""
        with self._lock:
            now = time.monotonic()
            cooldown = self._cooldown_until if honor_cooldown else 0.0
            slot = max(now, self._next_slot, cooldown)
            if slot >= deadline:
                if cooldown >= slot and cooldown > now:
                    raise SheetsAPIError("vượt giới hạn lượt đọc/quota Google Sheets API; hãy thử lại sau.", status_code=429)
                raise SheetsAPIError("Đã hết thời gian đọc báo cáo Sheets")
            self._next_slot = slot + self.min_interval
        if slot > now:
            time.sleep(slot - now)

    def note_throttled(self, delay: float) -> None:
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, time.monotonic() + delay)


_GATE = _RequestGate()


class GoogleSheetsConnector:
    """Đọc-only Google Sheets API v4. Dùng mock khi chưa có token/spreadsheet id (D-028)."""

    def __init__(
        self,
        spreadsheet_id: Optional[str] = None,
        access_token: Optional[str] = None,
        timeout: float = 30.0,
        deadline: Optional[float] = None,
        use_mock: Optional[bool] = None,
        mock_connector: Optional[MockSheetsConnector] = None,
    ) -> None:
        self._spreadsheet_id = spreadsheet_id or os.environ.get(SPREADSHEET_ID_ENV, "")
        self._access_token = access_token or os.environ.get(ACCESS_TOKEN_ENV, "")
        self._timeout = timeout
        self._deadline = deadline
        self._hidden_titles: set[str] = set()
        # use_mock=True: ép mock (test); use_mock=None: tự mock khi chưa đủ cấu hình (D-028)
        # Cấu hình đủ = spreadsheet id + (access token HOẶC service account google-auth)
        auth_available = bool(self._access_token) or service_account_configured()
        self._use_mock = not (self._spreadsheet_id and auth_available) if use_mock is None else use_mock
        if self._use_mock:
            self._mock = mock_connector or MockSheetsConnector()
        else:
            self._mock = None

    @property
    def mode(self) -> str:
        return "mock" if self._use_mock else "live"

    @property
    def auth_method(self) -> str:
        """Cách xác thực đang dùng: access_token | service_account | none (không lộ secret)."""
        if self._use_mock:
            return "none"
        return "access_token" if self._access_token else "service_account"

    @property
    def mock(self) -> Optional["MockSheetsConnector"]:
        return self._mock

    @property
    def spreadsheet_key(self) -> str:
        """Định danh workbook dùng cho mapping trong DB (live = spreadsheet id; mock = 'mock')."""
        return self._spreadsheet_id if not self._use_mock else "mock"

    def __repr__(self) -> str:  # phòng thủ: không bao giờ lộ token qua repr/log
        return f"GoogleSheetsConnector(mode={self.mode}, auth={self.auth_method})"

    def _bearer_token(self) -> str:
        """Token cho header Authorization: access token tĩnh hoặc service account (tự refresh)."""
        if self._access_token:
            return self._access_token
        return _SA_PROVIDER.bearer_token()

    # --- read-only surface (KHÔNG có method ghi — test introspection chặn thêm) ---

    def list_sheets(self) -> list[dict[str, Any]]:
        """Danh sách sheet: title, grid size. KHÔNG sửa workbook."""
        if self._use_mock:
            return self._mock.list_sheets()
        payload = self._api_get(
            f"/{self._spreadsheet_id}",
            {"fields": "sheets.properties(sheetId,title,hidden,gridProperties(rowCount,columnCount))"},
        )
        sheets = payload.get("sheets") or []
        result = []
        for sheet in sheets:
            props = (sheet.get("properties") or {})
            grid = props.get("gridProperties") or {}
            if props.get("title"):
                result.append(
                    {
                        "sheet_id": props.get("sheetId"),
                        "title": props["title"],
                        "grid_rows": grid.get("rowCount"),
                        "grid_columns": grid.get("columnCount"),
                        "hidden": bool(props.get("hidden", False)),
                    }
                )
        self._hidden_titles = {item["title"].casefold() for item in result if item["hidden"]}
        return result

    def read_grid(self, sheet_title: str) -> dict[str, Any]:
        """Đọc toàn bộ giá trị một sheet (GET values). KHÔNG sửa workbook."""
        if sheet_title.casefold() in self._hidden_titles:
            raise SheetsAPIError("Tab ẩn không được đọc dữ liệu", status_code=403)
        if self._use_mock:
            return self._mock.read_grid(sheet_title)
        read_range = _read_range(sheet_title)
        encoded_range = quote(read_range, safe="!:$'")
        payload = self._api_get(
            f"/{self._spreadsheet_id}/values/{encoded_range}",
            {},
        )
        rows = payload.get("values") or []
        if _restricted_to_a_to_l(sheet_title):
            rows = [row[:_READ_COLUMN_LIMIT] for row in rows]
        result = {"title": sheet_title, "rows": [list(row) for row in rows]}
        if _restricted_to_a_to_l(sheet_title):
            result["read_scope"] = "A:L"
        return result

    def read_sheet_detail(self, sheet_title: str) -> dict[str, Any]:
        """Đọc metadata chi tiết 1 sheet (GET spreadsheets.get, includeGridData).

        Trả về: giá trị ô + công thức + numberFormat + màu nền + note + vùng merge
        + locale workbook. CHỈ ĐỌC — dùng cho phân tích cấu trúc (D-028).
        """
        if sheet_title.casefold() in self._hidden_titles:
            raise SheetsAPIError("Tab ẩn không được đọc dữ liệu", status_code=403)
        if self._use_mock:
            return self._mock.read_sheet_detail(sheet_title)
        prefetched = self._prefetched_detail(sheet_title)
        if prefetched is not None:
            return prefetched
        payload = self._api_get(
            f"/{self._spreadsheet_id}",
            {
                "includeGridData": "true",
                "fields": _GRID_FIELDS,
                "ranges": _read_range(sheet_title),
            },
            parse_decimal_numbers=True,
        )
        sheets = payload.get("sheets") or []
        if not sheets:
            raise SheetsAPIError("Google Sheets API không trả dữ liệu sheet", status_code=404)
        return self._parse_sheet_detail(sheets[0], payload, sheet_title)

    def _detail_cache_key(self, sheet_title: str) -> tuple:
        digest = hashlib.sha256(self._bearer_token().encode()).digest()
        return ("detail", digest, self._spreadsheet_id, sheet_title.casefold())

    def _prefetched_detail(self, sheet_title: str) -> Optional[dict[str, Any]]:
        """Chi tiết tab đã nạp trước trong cùng `sheets_read_batch` (hoặc lỗi dùng chung của lượt đó)."""
        cache = _READ_BATCH_CACHE.get()
        if cache is None:
            return None
        cached = cache.get(self._detail_cache_key(sheet_title))
        if cached is None:
            return None
        if isinstance(cached, SheetsAPIError):
            raise cached
        return deepcopy(cached)

    def prefetch_sheet_details(self, sheet_titles: list[str], *, chunk_size: int = DETAIL_PREFETCH_CHUNK) -> int:
        """Nạp trước chi tiết nhiều tab bằng MỘT `spreadsheets.get` (nhiều `ranges`) cho mỗi chunk.

        Thay cho 1 request/tab. Chỉ có tác dụng bên trong `sheets_read_batch()`: kết quả nằm trong cache
        của lượt đó, `read_sheet_detail` sau đó đọc từ cache. Trả về số tab đã nạp thành công.

        - 401/403/429 là lỗi của cả workbook/quota → dùng chung cho mọi tab chưa nạp, không bắn thêm request.
        - Lỗi khác (400/404/5xx…) → bỏ qua chunk đó; từng tab sẽ tự đọc lẻ để cô lập tab lỗi.
        """
        cache = _READ_BATCH_CACHE.get()
        if self._use_mock or cache is None:
            return 0
        wanted: list[str] = []
        seen: set[str] = set()
        for title in sheet_titles:
            folded = (title or "").casefold()
            if not folded or folded in seen or folded in self._hidden_titles:
                continue
            seen.add(folded)
            if self._detail_cache_key(title) not in cache:
                wanted.append(title)
        loaded = 0
        headers = {"Authorization": f"Bearer {self._bearer_token()}"}
        url = f"{_SHEETS_API_BASE}/{self._spreadsheet_id}"
        for start in range(0, len(wanted), max(1, chunk_size)):
            chunk = wanted[start : start + max(1, chunk_size)]
            params: list[tuple[str, str]] = [("includeGridData", "true"), ("fields", _GRID_FIELDS)]
            params.extend(("ranges", _read_range(title)) for title in chunk)
            try:
                payload = self._request_get(url, params, headers, parse_decimal_numbers=True)
            except SheetsAPIError as exc:
                if exc.status_code in (401, 403, 429):
                    for title in wanted[start:]:
                        cache[self._detail_cache_key(title)] = exc
                    break
                continue
            by_title = {
                str((sheet.get("properties") or {}).get("title") or "").casefold(): sheet
                for sheet in payload.get("sheets") or []
            }
            for title in chunk:
                sheet = by_title.get(title.casefold())
                if sheet is None or not sheet.get("data"):
                    continue  # không chắc đã có lưới ô → để read_sheet_detail đọc lẻ
                cache[self._detail_cache_key(title)] = self._parse_sheet_detail(sheet, payload, title)
                loaded += 1
        return loaded

    def _parse_sheet_detail(self, sheet: dict[str, Any], payload: dict[str, Any], sheet_title: str) -> dict[str, Any]:
        restricted = _restricted_to_a_to_l(sheet_title)
        props = sheet.get("properties") or {}
        grid = props.get("gridProperties") or {}
        data = (sheet.get("data") or [{}])[0]
        merges = [
            {
                "start_row": m.get("startRowIndex", 0),
                "end_row": m.get("endRowIndex", 0),
                "start_col": m.get("startColumnIndex", 0),
                "end_col": m.get("endColumnIndex", 0),
            }
            for m in (sheet.get("merges") or [])
            if not restricted
            or (
                m.get("startColumnIndex", 0) < _READ_COLUMN_LIMIT
                and m.get("endColumnIndex", 0) > 0
            )
        ]
        rows: list[list[Any]] = []
        cells: list[list[dict[str, Any]]] = []
        for row_data in data.get("rowData") or []:
            value_row: list[Any] = []
            cell_row: list[dict[str, Any]] = []
            row_cells = row_data.get("values") or []
            if restricted:
                available_columns = max(0, _READ_COLUMN_LIMIT - int(data.get("startColumn", 0)))
                row_cells = row_cells[:available_columns]
            for cell in row_cells:
                entered = cell.get("userEnteredValue") or {}
                nf = (cell.get("effectiveFormat") or {}).get("numberFormat") or {}
                cell_row.append(
                    {
                        "formula": entered.get("formulaValue"),
                        "nf_type": nf.get("type"),
                        "nf_pattern": nf.get("pattern"),
                        "bg": _cell_color(cell),
                        "note": cell.get("note"),
                        "formatted": cell.get("formattedValue"),
                    }
                )
                value_row.append(_cell_value(cell))
            cells.append(cell_row)
            rows.append(value_row)
        result = {
            "title": props.get("title", sheet_title),
            "locale": _workbook_locale(payload),
            "grid_rows": grid.get("rowCount"),
            "grid_columns": grid.get("columnCount"),
            "start_row": data.get("startRow", 0),
            "start_column": data.get("startColumn", 0),
            "rows": rows,
            "cells": cells,
            "merges": merges,
        }
        if restricted:
            result["read_scope"] = "A:L"
        return result

    def batch_get_values(
        self,
        ranges: list[str],
        *,
        value_render_option: str = "UNFORMATTED_VALUE",
    ) -> dict[str, list[list[Any]]]:
        """Đọc hàng loạt các vùng ô (vd: ['Tab1'!C4:C, ...]) trong 1-2 HTTP request."""
        if not ranges:
            return {}
        if self._use_mock:
            return self._mock.batch_get_values(ranges, value_render_option=value_render_option)
        out: dict[str, list[list[Any]]] = {}
        chunk_size = 50
        for idx in range(0, len(ranges), chunk_size):
            chunk = ranges[idx : idx + chunk_size]
            params: list[tuple[str, str]] = [("ranges", r) for r in chunk]
            params.append(("valueRenderOption", value_render_option))
            payload = self._api_get(
                f"/{self._spreadsheet_id}/values:batchGet",
                params,
                parse_decimal_numbers=True,
            )
            value_ranges = payload.get("valueRanges") or []
            for req_range, vr in zip(chunk, value_ranges):
                out[req_range] = vr.get("values") or []
        return out

    def _api_get(
        self,
        path: str,
        params: dict[str, str] | list[tuple[str, str]],
        *,
        parse_decimal_numbers: bool = False,
    ) -> dict[str, Any]:
        url = f"{_SHEETS_API_BASE}{path}"
        headers = {"Authorization": f"Bearer {self._bearer_token()}"}
        cache = _READ_BATCH_CACHE.get()
        key = (hashlib.sha256(headers["Authorization"].encode()).digest(), path,
               json.dumps(params, sort_keys=isinstance(params, dict)), parse_decimal_numbers)
        if cache is not None and key in cache:
            cached = cache[key]
            if isinstance(cached, SheetsAPIError):
                raise cached
            return deepcopy(cached)
        try:
            payload = self._request_get(url, params, headers, parse_decimal_numbers=parse_decimal_numbers)
        except SheetsAPIError as exc:
            if cache is not None:
                cache[key] = exc
            raise
        if cache is not None:
            cache[key] = deepcopy(payload)
        return payload

    def _request_get(self, url, params, headers, *, parse_decimal_numbers: bool) -> dict[str, Any]:
        start = time.monotonic()
        # Deadline của caller là trần cứng. Không có deadline thì dành tối đa _RETRY_BUDGET_SECONDS cho việc
        # chờ qua cửa sổ quota; mỗi lần gọi HTTP vẫn bị giới hạn bởi self._timeout.
        deadline = self._deadline if self._deadline is not None else start + max(self._timeout, _RETRY_BUDGET_SECONDS)
        for attempt in range(_MAX_ATTEMPTS):
            if deadline - time.monotonic() <= 0:
                raise SheetsAPIError("Đã hết thời gian đọc báo cáo Sheets")
            # Lần thử lại đã tự chờ backoff nên không chờ cooldown (do chính nó đặt) thêm lần nữa.
            _GATE.wait_turn(deadline, honor_cooldown=attempt == 0)
            try:
                response = httpx.get(
                    url, params=params, headers=headers,
                    timeout=min(self._timeout, max(deadline - time.monotonic(), 0.1)),
                )
            except httpx.HTTPError as exc:
                raise SheetsAPIError(f"Google Sheets API không kết nối được: {type(exc).__name__}") from exc
            if response.status_code != 200:
                error = _response_error(response)
                if response.status_code == 429 and attempt < _MAX_ATTEMPTS - 1:
                    backoff = min(_BACKOFF_BASE_SECONDS * (2 ** attempt), _BACKOFF_CAP_SECONDS)
                    backoff += random.uniform(0, backoff * 0.25)
                    retry_after = _retry_after_seconds(response)
                    delay = max(backoff, min(retry_after, _RETRY_AFTER_CAP_SECONDS)) if retry_after else backoff
                    _GATE.note_throttled(delay)  # các luồng khác trong tiến trình cũng lùi lại
                    # Chỉ chờ khi còn deadline; nếu không, trả đúng lỗi 429 gốc thay vì ngủ quá hạn.
                    if delay < deadline - time.monotonic():
                        time.sleep(delay)
                        continue
                raise error
            try:
                return response.json(parse_float=Decimal) if parse_decimal_numbers else response.json()
            except ValueError as exc:
                raise SheetsAPIError("Google Sheets API trả body không hợp lệ") from exc


class MockSheetsConnector:
    """Workbook giả lập S6 (Q-007: cấu trúc thật chưa có). Chỉ phục vụ kiểm thử, không gọi mạng.

    Ô có thể là giá trị thường (str/int/float/None) hoặc dict giàu metadata:
    {"value": ..., "formula": "=SUM(A2:A5)", "nf": {"type": "CURRENCY", "pattern": "#,##0.00"},
     "bg": (r, g, b) 0..1, "note": "..."} — dùng để tái lập merged cells/công thức/
    định dạng số locale/màu phân cách trong kiểm thử cấu trúc bảng thật.
    """

    def __init__(
        self,
        workbook: Optional[dict[str, list[list[Any]]]] = None,
        locale: str = "vi_VN",
        merges: Optional[dict[str, list[dict[str, int]]]] = None,
    ) -> None:
        self.spreadsheet_key = "mock"
        self.locale = locale
        self._merges = {k: [dict(m) for m in v] for k, v in (merges or {}).items()}
        self._workbook = dict(workbook) if workbook else {k: [list(r) for r in v] for k, v in MOCK_WORKBOOK.items()}
        self.calls = {"list_sheets": 0, "read_grid": 0, "read_sheet_detail": 0}

    @property
    def mode(self) -> str:
        return "mock"

    def list_sheets(self) -> list[dict[str, Any]]:
        self.calls["list_sheets"] += 1
        return [
            {"sheet_id": index, "title": title, "grid_rows": len(rows), "grid_columns": max((len(r) for r in rows), default=0)}
            for index, (title, rows) in enumerate(sorted(self._workbook.items()))
        ]

    @staticmethod
    def _plain(value: Any) -> Any:
        if isinstance(value, dict):
            return value.get("value")
        return value

    def prefetch_sheet_details(self, sheet_titles: list[str], *, chunk_size: int = DETAIL_PREFETCH_CHUNK) -> int:
        """Mock không gọi mạng nên không cần nạp trước (cùng giao diện với connector live)."""
        return 0

    def read_grid(self, sheet_title: str) -> dict[str, Any]:
        self.calls["read_grid"] += 1
        if sheet_title not in self._workbook:
            raise SheetsAPIError("mock: sheet không tồn tại", status_code=400)
        rows = self._workbook[sheet_title]
        return {"title": sheet_title, "rows": [[self._plain(cell) for cell in row] for row in rows]}

    def batch_get_values(
        self,
        ranges: list[str],
        *,
        value_render_option: str = "UNFORMATTED_VALUE",
    ) -> dict[str, list[list[Any]]]:
        self.calls["read_grid"] += 1
        out: dict[str, list[list[Any]]] = {}
        for req_range in ranges:
            sheet_part = req_range.split("!", 1)[0].strip()
            if sheet_part.startswith("'") and sheet_part.endswith("'"):
                sheet_part = sheet_part[1:-1].replace("''", "'")
            if sheet_part not in self._workbook:
                raise SheetsAPIError(f"mock: sheet '{sheet_part}' không tồn tại", status_code=400)
            rows = self._workbook[sheet_part]
            out[req_range] = [
                [self._plain(row[2])] if len(row) > 2 else []
                for row in rows[3:]
            ]
        return out

    def read_sheet_detail(self, sheet_title: str) -> dict[str, Any]:
        self.calls["read_sheet_detail"] += 1
        if sheet_title not in self._workbook:
            raise SheetsAPIError("mock: sheet không tồn tại", status_code=400)
        rows = self._workbook[sheet_title]
        width = max((len(r) for r in rows), default=0)
        value_rows: list[list[Any]] = []
        cell_rows: list[list[dict[str, Any]]] = []
        for row in rows:
            value_row: list[Any] = []
            cell_row: list[dict[str, Any]] = []
            for cell in row:
                if isinstance(cell, dict):
                    value = cell.get("value")
                    cell_row.append(
                        {
                            "formula": cell.get("formula"),
                            "nf_type": (cell.get("nf") or {}).get("type"),
                            "nf_pattern": (cell.get("nf") or {}).get("pattern"),
                            "bg": tuple(cell["bg"]) if cell.get("bg") else None,
                            "note": cell.get("note"),
                            "formatted": cell.get("formatted"),
                        }
                    )
                else:
                    value = cell
                    cell_row.append({"formula": None, "nf_type": None, "nf_pattern": None, "bg": None, "note": None, "formatted": None})
                value_row.append(value)
            while len(value_row) < width:
                value_row.append(None)
                cell_row.append({"formula": None, "nf_type": None, "nf_pattern": None, "bg": None, "note": None, "formatted": None})
            value_rows.append(value_row)
            cell_rows.append(cell_row)
        return {
            "title": sheet_title,
            "locale": self.locale,
            "grid_rows": len(rows),
            "grid_columns": width,
            "rows": value_rows,
            "cells": cell_rows,
            "merges": [dict(m) for m in self._merges.get(sheet_title, [])],
        }


# Fixture giả lập — NHÃN RÕ là mock, không phải cấu trúc bảng thật (Q-007 đang chờ).
MOCK_WORKBOOK: dict[str, list[list[Any]]] = {
    "Chi tiêu": [
        ["Ngày", "Mã campaign", "Chi tiêu (USD)", "Ad Account", "Ghi chú"],
        ["25/10/2026", "1025-KH Alpha", "1,234.56", "act_1", ""],
        ["25/10/2026", "1025-KH Beta", "888.11", "act_1", "đã đối soát"],
        ["26/10/2026", "2510-KH Alpha", "1.234,56", "act_2", None],
    ],
    "Công nợ": [
        ["Khách", "Nợ đầu kỳ", "Nạp", "Chi tiêu", "Nợ cuối kỳ"],
        ["KH Alpha", "5.000.000", "2,000,000", "1.500.000", "5.700.000"],
        ["KH Beta", " VND 2.500.000 ", "", "0", ""],
    ],
    "Khách hàng": [
        ["Tên khách", "Telegram", "Ghi chú"],
        ["KH Alpha", "@alpha_user", "phí 4%"],
        ["KH Beta", "@beta_user", ""],
    ],
    "Tỷ giá": [
        ["Ngày", "USDT/VND"],
        ["25/10/2026", "25,500"],
        ["26/10/2026", "25600"],
    ],
}


def build_connector(
    spreadsheet_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> GoogleSheetsConnector:
    """Factory chuẩn: cấu hình từ env/kho, không truyền tay rải rác."""
    return GoogleSheetsConnector(spreadsheet_id=spreadsheet_id, access_token=access_token)
