"""Kho cấu hình tích hợp nhập trên web (thay cho việc đặt từng biến môi trường).

Thiết kế:
- Chỉ các khóa trong REGISTRY (whitelist) mới được lưu; mọi giá trị mã hóa Fernet bằng
  ADSOS_EXCHANGE_MASTER_KEY — biến nền duy nhất bắt buộc còn lại ở env (không thể tự lưu
  chính khóa mã hóa trong DB).
- Giá trị trong DB ưu tiên hơn biến môi trường; xóa khỏi DB → quay về giá trị env ban đầu.
- Áp dụng bằng cách ghi vào ``settings`` (pydantic) hoặc ``os.environ`` của tiến trình —
  các connector đọc từ hai nơi này lúc gọi nên không cần sửa từng connector. Hệ thống chạy
  một tiến trình (Railway numReplicas=1); nhiều worker thì cần khởi động lại để đồng bộ.
- Không bao giờ trả lại giá trị bí mật qua API; không log giá trị.
- Cờ ghi thật (META_WRITES_ENABLED, CUSTOMER_SHEETS_WRITES_ENABLED) CỐ Ý không nằm trong
  whitelist: bật ghi tiền/Sheets thật phải qua quyết định riêng (AGENTS.md), không qua form.
"""

from __future__ import annotations

import hmac
import json
import logging
from decimal import Decimal
import os
import re
import secrets
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.google_service_account import SERVICE_ACCOUNT_DECRYPT_ERROR, _parse_service_account_json
from app.models.app_setting import AppSetting, hashed_setting_key

logger = logging.getLogger(__name__)

FACEBOOK_CALLBACK_PATH = "/api/v1/oauth/facebook/callback"
TELEGRAM_DELIVERY_PAUSE_KEY = "TELEGRAM_DELIVERY_PAUSED"
GOOGLE_SERVICE_ACCOUNT_KEY = "GOOGLE_SERVICE_ACCOUNT_JSON"


class AppSettingsError(Exception):
    """Lỗi cấu hình có thông báo tiếng Việt và mã HTTP gợi ý."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class AppSettingsValidationError(AppSettingsError):
    def __init__(self, errors: dict[str, str]) -> None:
        super().__init__("Giá trị cấu hình không hợp lệ", 422)
        self.errors = errors


# --------------------------------------------------------------------- chuẩn hóa
def _clean(raw: Any) -> str:
    """Bỏ BOM, khoảng trắng đầu/cuối và cặp nháy bao quanh (lỗi hay gặp khi dán vào ô nhập)."""
    text = str(raw if raw is not None else "").replace("﻿", "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


def _single_line(raw: Any, label: str) -> str:
    text = _clean(raw)
    if not text:
        raise ValueError(f"{label} không được để trống")
    if re.search(r"\s", text):
        raise ValueError(f"{label} không được chứa khoảng trắng hoặc xuống dòng")
    return text


def _pattern(label: str, regex: str, hint: str) -> Callable[[Any], str]:
    compiled = re.compile(regex)

    def check(raw: Any) -> str:
        text = _single_line(raw, label)
        if not compiled.fullmatch(text):
            raise ValueError(f"{label} không đúng định dạng: {hint}")
        return text

    return check


def _facebook_redirect(raw: Any) -> str:
    text = _single_line(raw, "Redirect URI")
    parts = urlsplit(text)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise ValueError("Redirect URI phải dùng HTTPS (chỉ localhost được dùng HTTP)")
    if not parts.hostname:
        raise ValueError("Redirect URI thiếu tên miền")
    if parts.query or parts.fragment:
        raise ValueError("Redirect URI không được có query hoặc fragment")
    if parts.path != FACEBOOK_CALLBACK_PATH:
        raise ValueError(f"Redirect URI phải kết thúc bằng {FACEBOOK_CALLBACK_PATH}")
    return text


def _service_account_json(raw: Any) -> str:
    data = _parse_service_account_json(str(raw if raw is not None else ""))
    if data.get("type") != "service_account":
        raise ValueError('Đây không phải khóa Service Account (thiếu "type": "service_account")')
    email = str(data.get("client_email") or "")
    key = data.get("private_key")
    if "@" not in email:
        raise ValueError("Khóa thiếu client_email")
    if not isinstance(key, str) or "PRIVATE KEY" not in key:
        raise ValueError("Khóa thiếu private_key hợp lệ")
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def _spreadsheet_id(raw: Any) -> str:
    from app.connectors.sheets import parse_spreadsheet_url

    text = _single_line(raw, "Spreadsheet")
    try:
        return parse_spreadsheet_url(text)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc


def _bool(raw: Any) -> str:
    text = str(raw).strip().lower()
    if text in {"true", "1", "yes", "on"}:
        return "true"
    if text in {"false", "0", "no", "off"}:
        return "false"
    raise ValueError("Giá trị phải là bật hoặc tắt")


def _origins(raw: Any) -> str:
    text = _clean(raw)
    items = [item.strip().rstrip("/") for item in text.split(",") if item.strip()]
    if not items:
        raise ValueError("Cần ít nhất một origin, ví dụ https://ads.vextech.vn")
    for item in items:
        parts = urlsplit(item)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.path not in {"", "/"} or parts.query:
            raise ValueError(f"Origin không hợp lệ: {item}")
    return ",".join(items)


# --------------------------------------------------------------------- whitelist
@dataclass(frozen=True)
class SettingSpec:
    key: str
    group: str
    label: str
    help: str
    kind: str  # text | secret | secret_text (nhiều dòng) | bool
    target: tuple[str, str]  # ("settings", thuộc_tính) | ("env", TÊN_BIẾN)
    normalize: Callable[[Any], str]
    placeholder: str = ""


REGISTRY: tuple[SettingSpec, ...] = (
    SettingSpec(
        "FACEBOOK_APP_ID", "facebook", "App ID",
        "Meta for Developers → App → Settings → Basic → App ID.",
        "text", ("settings", "facebook_app_id"),
        _pattern("App ID", r"\d{8,20}", "chỉ gồm 8–20 chữ số"), "1129040860035919",
    ),
    SettingSpec(
        "FACEBOOK_APP_SECRET", "facebook", "App Secret",
        "Settings → Basic → App Secret (bấm Hiện). Nếu từng lộ, hãy Reset trên Meta rồi nhập lại tại đây.",
        "secret", ("settings", "facebook_app_secret"),
        _pattern("App Secret", r"[A-Za-z0-9]{20,64}", "20–64 ký tự chữ và số"), "",
    ),
    SettingSpec(
        "FACEBOOK_REDIRECT_URI", "facebook", "Redirect URI",
        "Phải khớp từng ký tự với Valid OAuth Redirect URIs trong Meta App (Facebook Login → Settings).",
        "text", ("settings", "facebook_redirect_uri"),
        _facebook_redirect, f"https://api.vextech.vn{FACEBOOK_CALLBACK_PATH}",
    ),
    SettingSpec(
        GOOGLE_SERVICE_ACCOUNT_KEY, "google_sheets", "Service Account JSON",
        "Dán nguyên nội dung file khóa .json (Google Cloud → IAM → Service Accounts → Keys). "
        "Chỉ cần quyền xem; hãy chia sẻ bảng tính cho email của service account.",
        "secret_text", ("env", "ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON"), _service_account_json, "",
    ),
    SettingSpec(
        "GOOGLE_SHEETS_SPREADSHEET_ID", "google_sheets", "Bảng tính (ID hoặc link)",
        "Dán link Google Sheets hoặc ID — hệ thống tự lấy ID.",
        "text", ("env", "ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID"), _spreadsheet_id,
        "https://docs.google.com/spreadsheets/d/…",
    ),
    SettingSpec(
        "TRON_WALLET_ADDRESS", "tron", "Địa chỉ ví USDT (TRC20)",
        "Địa chỉ ví chung để đọc số dư on-chain (chỉ đọc).",
        "text", ("settings", "tron_wallet_address"),
        _pattern("Địa chỉ ví", r"T[1-9A-HJ-NP-Za-km-z]{33}", "bắt đầu bằng T, dài 34 ký tự"), "T…",
    ),
    SettingSpec(
        "TRON_API_KEY", "tron", "TronGrid API Key (tùy chọn)",
        "Có khóa thì ít bị giới hạn tốc độ. Lấy tại trongrid.io.",
        "secret", ("settings", "tron_api_key"),
        _pattern("TronGrid API Key", r"[A-Za-z0-9-]{16,64}", "16–64 ký tự chữ, số, gạch ngang"), "",
    ),
    SettingSpec(
        "GEMINI_API_KEY", "ai", "Gemini API Key",
        "Google AI Studio → Get API key. Dùng cho AI Copilot.",
        "secret", ("settings", "gemini_api_key"),
        _pattern("Gemini API Key", r"[A-Za-z0-9_-]{20,128}", "20–128 ký tự chữ, số, gạch"), "",
    ),
    SettingSpec(
        "GEMINI_MODEL", "ai", "Tên model Gemini",
        "Để trống/không đổi nếu không chắc.",
        "text", ("settings", "gemini_model"),
        _pattern("Tên model", r"[A-Za-z0-9._-]{3,64}", "chữ, số, chấm, gạch"), "gemini-2.5-flash",
    ),
    SettingSpec(
        "EXCHANGE_ALLOW_REMOTE", "exchange", "Cho phép Binance/PingPong chạy trên server",
        "Bật khi dùng khóa CHỈ ĐỌC. Vẫn bắt buộc mã quản trị, origin hợp lệ và ép khóa chỉ-đọc.",
        "bool", ("settings", "exchange_allow_remote"), _bool, "",
    ),
    SettingSpec(
        "EXCHANGE_UI_ORIGINS", "exchange", "Origin giao diện được phép",
        "Các tên miền giao diện được gọi API ví/sàn, cách nhau bằng dấu phẩy.",
        "text", ("settings", "exchange_ui_origins"), _origins, "https://ads.vextech.vn",
    ),
)

SPEC_BY_KEY: dict[str, SettingSpec] = {spec.key: spec for spec in REGISTRY}

GROUPS: tuple[dict[str, Any], ...] = (
    {"id": "facebook", "label": "Facebook / Meta App",
     "description": "Đăng nhập OAuth và đồng bộ tài sản quảng cáo.", "testable": True, "link": None},
    {"id": "telegram", "label": "Telegram Bot",
     "description": "Bot token, webhook và cảnh báo đã có form riêng, lưu mã hóa trong DB.",
     "testable": False, "link": "/telegram"},
    {"id": "google_sheets", "label": "Google Sheets",
     "description": "Đọc bảng tính đối soát (chỉ đọc).", "testable": True, "link": None},
    {"id": "tron", "label": "Ví USDT (TRON)",
     "description": "Đọc số dư USDT TRC20 on-chain (chỉ đọc).", "testable": True, "link": None},
    {"id": "ai", "label": "AI Copilot",
     "description": "Trợ lý AI dùng Gemini.", "testable": True, "link": None},
    {"id": "exchange", "label": "Binance & PingPong",
     "description": "Khóa API chỉ-đọc nhập tại trang Ví & sàn; tại đây chỉ bật/tắt chế độ chạy trên server.",
     "testable": False, "link": "/config/wallets"},
)


# --------------------------------------------------------------------- mã hóa
def _fernet() -> Fernet:
    key = (settings.exchange_master_key or "").strip()
    if not key:
        raise AppSettingsError(
            "Chưa đặt biến môi trường ADSOS_EXCHANGE_MASTER_KEY (khóa mã hóa Fernet) trên máy chủ nên "
            "chưa thể lưu cấu hình. Đây là biến duy nhất phải đặt bằng env.", 503)
    try:
        return Fernet(key.encode("utf-8"))
    except Exception as exc:
        raise AppSettingsError("ADSOS_EXCHANGE_MASTER_KEY không phải Fernet key hợp lệ.", 503) from exc


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode("ascii")).decode("utf-8")


def telegram_delivery_paused(session: Session) -> bool:
    # Đọc từ DB mỗi lượt gửi để cả webhook, polling và scheduler thấy cùng trạng thái.
    token = session.scalar(select(AppSetting.encrypted_value).where(AppSetting.key == TELEGRAM_DELIVERY_PAUSE_KEY))
    if token is None:
        return False
    try:
        return _decrypt(token) != "false"
    except (AppSettingsError, InvalidToken, UnicodeError):
        return True


def save_telegram_delivery_pause(session: Session, paused: bool) -> None:
    token = _encrypt("true" if paused else "false")
    row = session.get(AppSetting, TELEGRAM_DELIVERY_PAUSE_KEY)
    if row is None:
        session.add(AppSetting(key=TELEGRAM_DELIVERY_PAUSE_KEY, encrypted_value=token, updated_by="telegram_admin"))
    else:
        row.encrypted_value = token
        row.updated_by = "telegram_admin"


TELEGRAM_DAILY_REPORT_CONFIG_KEY = "telegram.daily_customer_report"


_HHMM_RE = r"(?:[01]\d|2[0-3]):[0-5]\d"
_CHAT_ID_RE = r"-?[1-9]\d{0,19}"
DEFAULT_MIN_UPDATED_RATIO_PCT = 20  # D-131
DEFAULT_STAFF_REMINDER_TIME = "08:50"  # D-132


def _valid_ratio(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100


def get_telegram_daily_report_config(session: Session) -> dict[str, Any]:
    """Cấu hình báo cáo ngân sách hàng ngày: enabled, send_time (HH:MM), admin_summary_time (D-127; "" = mặc định D-126),
    min_updated_ratio_pct (D-131; 0 = tắt tạm hoãn) và notify_staff_chat_id ("" = không báo nhóm nhân viên),
    staff_reminder_enabled/staff_reminder_time (D-132: nhắc nhóm nhân viên cập nhật Sheet)."""
    import json
    import re

    default = {"enabled": False, "send_time": "09:30", "admin_summary_time": "",
               "min_updated_ratio_pct": DEFAULT_MIN_UPDATED_RATIO_PCT, "notify_staff_chat_id": "",
               "staff_reminder_enabled": False, "staff_reminder_time": DEFAULT_STAFF_REMINDER_TIME}
    token = session.scalar(
        select(AppSetting.encrypted_value).where(AppSetting.key == TELEGRAM_DAILY_REPORT_CONFIG_KEY)
    )
    if token is None:
        return default
    try:
        parsed = json.loads(_decrypt(token))
        if not isinstance(parsed, dict):
            return default
        send_time = str(parsed.get("send_time") or "09:30").strip()
        if len(send_time) != 5 or send_time[2] != ":":
            send_time = "09:30"
        summary_time = str(parsed.get("admin_summary_time") or "").strip()
        if not re.fullmatch(_HHMM_RE, summary_time):
            summary_time = ""  # bản ghi cũ/không hợp lệ → hành vi mặc định
        ratio = parsed.get("min_updated_ratio_pct")
        staff_chat = str(parsed.get("notify_staff_chat_id") or "").strip()
        reminder_time = str(parsed.get("staff_reminder_time") or "")
        return {"enabled": bool(parsed.get("enabled", False)), "send_time": send_time, "admin_summary_time": summary_time,
                "min_updated_ratio_pct": ratio if _valid_ratio(ratio) else DEFAULT_MIN_UPDATED_RATIO_PCT,
                "notify_staff_chat_id": staff_chat if re.fullmatch(_CHAT_ID_RE, staff_chat) else "",
                "staff_reminder_enabled": parsed.get("staff_reminder_enabled") is True,
                "staff_reminder_time": reminder_time if re.fullmatch(_HHMM_RE, reminder_time) else DEFAULT_STAFF_REMINDER_TIME}
    except Exception:
        return default


def save_telegram_daily_report_config(
    session: Session, *, enabled: bool, send_time: str, admin_summary_time: Optional[str] = None,
    min_updated_ratio_pct: Optional[int] = None, notify_staff_chat_id: Optional[str] = None,
    staff_reminder_enabled: Optional[bool] = None, staff_reminder_time: Optional[str] = None,
) -> dict[str, Any]:
    """Các tham số tùy chọn: None = giữ giá trị đang lưu. `admin_summary_time`: "" = xóa (về mặc định D-126); "HH:MM" = đặt giờ gửi tổng kết."""
    import json
    import re

    clean_time = send_time.strip()
    if not re.fullmatch(_HHMM_RE, clean_time):
        raise AppSettingsError("Giờ gửi phải theo định dạng HH:MM (00:00 - 23:59).")
    if admin_summary_time is None:
        clean_summary = get_telegram_daily_report_config(session)["admin_summary_time"]
    else:
        clean_summary = admin_summary_time.strip()
        if clean_summary and not re.fullmatch(_HHMM_RE, clean_summary):
            raise AppSettingsError("Giờ gửi tin tổng kết Admin phải theo định dạng HH:MM (00:00 - 23:59) hoặc để trống.")
    current = get_telegram_daily_report_config(session)
    ratio = current["min_updated_ratio_pct"] if min_updated_ratio_pct is None else min_updated_ratio_pct
    if not _valid_ratio(ratio):
        raise AppSettingsError("Ngưỡng tạm hoãn phải là số nguyên từ 0 đến 100.")
    staff_chat = current["notify_staff_chat_id"] if notify_staff_chat_id is None else notify_staff_chat_id.strip()
    if staff_chat and not re.fullmatch(_CHAT_ID_RE, staff_chat):
        raise AppSettingsError("Chat ID nhóm nhân viên phải là số (ví dụ -1001234567890) hoặc để trống.")
    reminder_on = current["staff_reminder_enabled"] if staff_reminder_enabled is None else bool(staff_reminder_enabled)
    reminder_time = current["staff_reminder_time"] if staff_reminder_time is None else staff_reminder_time.strip()
    if not re.fullmatch(_HHMM_RE, reminder_time):
        raise AppSettingsError("Giờ nhắc nhân viên phải theo định dạng HH:MM (00:00 - 23:59).")
    if reminder_on and not staff_chat:
        raise AppSettingsError("Cần nhập Chat ID nhóm nhân viên trước khi bật nhắc nhân viên.")
    payload = {"enabled": bool(enabled), "send_time": clean_time, "admin_summary_time": clean_summary,
               "min_updated_ratio_pct": ratio, "notify_staff_chat_id": staff_chat,
               "staff_reminder_enabled": reminder_on, "staff_reminder_time": reminder_time}
    token = _encrypt(json.dumps(payload))
    row = session.get(AppSetting, TELEGRAM_DAILY_REPORT_CONFIG_KEY)
    if row is None:
        session.add(AppSetting(key=TELEGRAM_DAILY_REPORT_CONFIG_KEY, encrypted_value=token, updated_by="telegram_admin"))
    else:
        row.encrypted_value = token
        row.updated_by = "telegram_admin"
    return payload


REALTIME_MONITOR_CONFIG_KEY = "agency.realtime_monitor_config"
ALLOWED_CRON_INTERVALS = (5, 10, 15, 30)


def get_realtime_monitor_config(session: Session) -> dict[str, Any]:
    """Đọc cấu hình Ví TRC20, Ngân hàng và Cron giám sát realtime."""
    import json

    default: dict[str, Any] = {
        "usdt_trc20_address": "",
        "bank_bin": "",
        "bank_name": "",
        "bank_account_number": "",
        "bank_account_holder": "",
        "bank_transfer_note": "",
        "cron_enabled": True,
        "cron_interval_minutes": 5,
        "cron_active_start": "07:00",
        "cron_active_end": "23:59",
    }
    token = session.scalar(
        select(AppSetting.encrypted_value).where(AppSetting.key == REALTIME_MONITOR_CONFIG_KEY)
    )
    if token is None:
        return default
    try:
        parsed = json.loads(_decrypt(token))
        if not isinstance(parsed, dict):
            return default
        interval = int(parsed.get("cron_interval_minutes", 5))
        if interval not in ALLOWED_CRON_INTERVALS:
            interval = 5
        start = str(parsed.get("cron_active_start") or "07:00").strip()
        end = str(parsed.get("cron_active_end") or "23:59").strip()
        return {
            "usdt_trc20_address": str(parsed.get("usdt_trc20_address") or "").strip(),
            "bank_bin": str(parsed.get("bank_bin") or "").strip(),
            "bank_name": str(parsed.get("bank_name") or "").strip(),
            "bank_account_number": str(parsed.get("bank_account_number") or "").strip(),
            "bank_account_holder": str(parsed.get("bank_account_holder") or "").strip(),
            "bank_transfer_note": str(parsed.get("bank_transfer_note") or "").strip(),
            "cron_enabled": bool(parsed.get("cron_enabled", True)),
            "cron_interval_minutes": interval,
            "cron_active_start": start if len(start) == 5 and start[2] == ":" else "07:00",
            "cron_active_end": end if len(end) == 5 and end[2] == ":" else "23:59",
        }
    except Exception:
        return default


def realtime_cron_block_reason(session: Session, now: Any) -> Optional[dict[str, str]]:
    """None nếu job giám sát định kỳ được phép chạy; ngược lại là lý do (cờ tắt / ngoài khung giờ VN)."""
    from zoneinfo import ZoneInfo

    cfg = get_realtime_monitor_config(session)
    if not cfg.get("cron_enabled", True):
        return {"status": "DISABLED"}
    vn_hhmm = now.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%H:%M")
    start = cfg.get("cron_active_start", "07:00")
    end = cfg.get("cron_active_end", "23:59")
    inside = start <= vn_hhmm <= end if start <= end else (vn_hhmm >= start or vn_hhmm <= end)
    return None if inside else {"status": "OUTSIDE_ACTIVE_HOURS", "vn_time": vn_hhmm}


def save_realtime_monitor_config(
    session: Session,
    data: dict[str, Any],
    updated_by: str = "admin",
) -> dict[str, Any]:
    import json
    import re

    interval = int(data.get("cron_interval_minutes", 5))
    if interval not in ALLOWED_CRON_INTERVALS:
        raise AppSettingsError("Chu kỳ Cron chỉ hỗ trợ 5, 10, 15 hoặc 30 phút.")
    start = str(data.get("cron_active_start") or "07:00").strip()
    end = str(data.get("cron_active_end") or "23:59").strip()
    time_re = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
    if not time_re.fullmatch(start) or not time_re.fullmatch(end):
        raise AppSettingsError("Khung giờ hoạt động phải theo định dạng HH:MM (00:00 - 23:59).")

    payload = {
        "usdt_trc20_address": str(data.get("usdt_trc20_address") or "").strip(),
        "bank_bin": str(data.get("bank_bin") or "").strip(),
        "bank_name": str(data.get("bank_name") or "").strip(),
        "bank_account_number": str(data.get("bank_account_number") or "").strip(),
        "bank_account_holder": str(data.get("bank_account_holder") or "").strip(),
        "bank_transfer_note": str(data.get("bank_transfer_note") or "").strip(),
        "cron_enabled": bool(data.get("cron_enabled", True)),
        "cron_interval_minutes": interval,
        "cron_active_start": start,
        "cron_active_end": end,
    }
    token = _encrypt(json.dumps(payload))
    row = session.get(AppSetting, REALTIME_MONITOR_CONFIG_KEY)
    if row is None:
        session.add(AppSetting(key=REALTIME_MONITOR_CONFIG_KEY, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    return payload


TELEGRAM_DAILY_BROADCAST_CONFIG_KEY = "telegram.daily_customer_broadcast"
ALLOWED_BROADCAST_TYPES = ("Nhắc nhở", "Chúc mừng", "Khuyến mãi", "Thông báo")


def get_daily_broadcast_config(session: Session) -> dict[str, Any]:
    """Đọc cấu hình gửi tin nhắn thông báo/khuyến mãi/chúc mừng tự động hàng ngày."""
    import json

    default: dict[str, Any] = {
        "enabled": False,
        "send_time": "09:00",
        "message_type": "Thông báo",
        "message_template": "Xin chào {customer_name}, chúc bạn một ngày chạy quảng cáo hiệu quả!",
        "recipient_mode": "all",
        "customer_ids": [],
    }
    token = session.scalar(
        select(AppSetting.encrypted_value).where(AppSetting.key == TELEGRAM_DAILY_BROADCAST_CONFIG_KEY)
    )
    if token is None:
        return default
    try:
        parsed = json.loads(_decrypt(token))
        if not isinstance(parsed, dict):
            return default
        send_time = str(parsed.get("send_time") or "09:00").strip()
        if len(send_time) != 5 or send_time[2] != ":":
            send_time = "09:00"
        mtype = str(parsed.get("message_type") or "Thông báo").strip()
        if mtype not in ALLOWED_BROADCAST_TYPES:
            mtype = "Thông báo"
        rmode = str(parsed.get("recipient_mode") or "all").strip()
        if rmode not in ("all", "selected"):
            rmode = "all"
        cids = [int(x) for x in (parsed.get("customer_ids") or []) if str(x).isdigit()]
        return {
            "enabled": bool(parsed.get("enabled", False)),
            "send_time": send_time,
            "message_type": mtype,
            "message_template": str(parsed.get("message_template") or default["message_template"]),
            "recipient_mode": rmode,
            "customer_ids": cids,
        }
    except Exception:
        return default


def save_daily_broadcast_config(session: Session, data: dict[str, Any], updated_by: str = "telegram_admin") -> dict[str, Any]:
    import json
    import re

    send_time = str(data.get("send_time") or "09:00").strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", send_time):
        raise AppSettingsError("Giờ gửi phải theo định dạng HH:MM (00:00 - 23:59).")
    mtype = str(data.get("message_type") or "Thông báo").strip()
    if mtype not in ALLOWED_BROADCAST_TYPES:
        mtype = "Thông báo"
    rmode = str(data.get("recipient_mode") or "all").strip()
    if rmode not in ("all", "selected"):
        rmode = "all"
    template = str(data.get("message_template") or "").strip()
    if not template:
        raise AppSettingsError("Nội dung tin nhắn không được để trống.")
    cids = sorted({int(x) for x in (data.get("customer_ids") or []) if str(x).isdigit()})

    payload = {
        "enabled": bool(data.get("enabled", False)),
        "send_time": send_time,
        "message_type": mtype,
        "message_template": template,
        "recipient_mode": rmode,
        "customer_ids": cids,
    }
    token = _encrypt(json.dumps(payload, ensure_ascii=False))
    row = session.get(AppSetting, TELEGRAM_DAILY_BROADCAST_CONFIG_KEY)
    if row is None:
        session.add(AppSetting(key=TELEGRAM_DAILY_BROADCAST_CONFIG_KEY, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    return payload


# --------------------------------------------------------------------- áp dụng vào tiến trình
_ORIGINAL: dict[str, Any] = {}


def _read_target(spec: SettingSpec) -> Any:
    kind, name = spec.target
    return getattr(settings, name) if kind == "settings" else os.environ.get(name)


def _remember(spec: SettingSpec) -> None:
    _ORIGINAL.setdefault(spec.key, _read_target(spec))


def _apply(spec: SettingSpec, value: Optional[str]) -> None:
    """value=None → khôi phục giá trị gốc (env/mặc định) từ trước khi có override."""
    _remember(spec)
    kind, name = spec.target
    if kind == "settings":
        if value is None:
            setattr(settings, name, _ORIGINAL[spec.key])
        else:
            setattr(settings, name, (value == "true") if spec.kind == "bool" else value)
        return
    if value is None:
        original = _ORIGINAL[spec.key]
        if original is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = original
    else:
        os.environ[name] = value


def reset_overrides() -> None:
    """Khôi phục toàn bộ giá trị gốc (dùng cho test)."""
    for key in list(_ORIGINAL):
        spec = SPEC_BY_KEY.get(key)
        if spec is not None:
            _apply(spec, None)
    _ORIGINAL.clear()


def load_overrides(session: Session) -> dict[str, list[str]]:
    """Đọc DB, giải mã và áp vào tiến trình. Gọi khi khởi động và sau mỗi lần lưu."""
    applied: list[str] = []
    failed: list[str] = []
    rows = session.scalars(select(AppSetting)).all()
    for row in rows:
        spec = SPEC_BY_KEY.get(row.key)
        if spec is None:
            continue  # khóa đã bị gỡ khỏi whitelist: bỏ qua
        try:
            _apply(spec, _decrypt(row.encrypted_value))
            applied.append(row.key)
        except (AppSettingsError, InvalidToken, UnicodeError):
            failed.append(row.key)
            if row.key == GOOGLE_SERVICE_ACCOUNT_KEY:
                logger.warning(SERVICE_ACCOUNT_DECRYPT_ERROR)
            else:
                logger.warning("Không giải mã được cấu hình %s (khóa mã hóa đã đổi?)", row.key)
    return {"applied": applied, "failed": failed}


# --------------------------------------------------------------------- ghi / xóa
def validate_values(values: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    cleaned: dict[str, str] = {}
    for key, raw in values.items():
        spec = SPEC_BY_KEY.get(key)
        if spec is None:
            errors[key] = "Khóa cấu hình không được hỗ trợ"
            continue
        try:
            cleaned[key] = spec.normalize(raw)
        except ValueError as exc:
            errors[key] = str(exc)
    if errors:
        raise AppSettingsValidationError(errors)
    return cleaned


def save_values(session: Session, values: dict[str, Any], actor: str) -> list[str]:
    """Kiểm tra toàn bộ rồi mới ghi (hoặc không ghi gì). Trả về danh sách khóa đã lưu."""
    cleaned = validate_values(values)
    encrypted = {key: _encrypt(value) for key, value in cleaned.items()}  # lỗi khóa mã hóa → trước khi ghi
    for key, token in encrypted.items():
        row = session.get(AppSetting, key)
        if row is None:
            session.add(AppSetting(key=key, encrypted_value=token, updated_by=actor))
        else:
            row.encrypted_value = token
            row.updated_by = actor
    session.flush()
    for key, value in cleaned.items():
        _apply(SPEC_BY_KEY[key], value)
    return sorted(cleaned)


def clear_value(session: Session, key: str) -> bool:
    spec = SPEC_BY_KEY.get(key)
    if spec is None:
        raise AppSettingsError("Khóa cấu hình không được hỗ trợ", 404)
    row = session.get(AppSetting, key)
    if row is None:
        return False
    session.delete(row)
    session.flush()
    _apply(spec, None)
    return True


# --------------------------------------------------------------------- mô tả trạng thái
def _current_text(spec: SettingSpec) -> str:
    value = _read_target(spec)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value or "")


def _secret_hint(spec: SettingSpec, value: str) -> Optional[str]:
    if spec.kind == "secret_text":
        try:
            return str(_parse_service_account_json(value).get("client_email") or "") or None
        except ValueError:
            return None
    if spec.kind == "secret" and len(value) >= 12:
        return "••••" + value[-4:]
    return None


def describe_item(spec: SettingSpec, row: Optional[AppSetting]) -> dict[str, Any]:
    original = _ORIGINAL[spec.key] if spec.key in _ORIGINAL else _read_target(spec)
    source = "none"
    current = _current_text(spec)
    if row is not None:
        try:
            _decrypt(row.encrypted_value)
            source = "db"
        except (AppSettingsError, InvalidToken, UnicodeError):
            source = "db_error"
    elif spec.kind == "bool" or str(original or "").strip():
        source = "env"
    if spec.kind == "bool":
        source = source if source != "none" else "env"
    configured = source in {"db", "env"} and (spec.kind == "bool" or bool(current.strip()))
    item: dict[str, Any] = {
        "key": spec.key, "label": spec.label, "help": spec.help, "kind": spec.kind,
        "placeholder": spec.placeholder, "configured": configured, "source": source,
        "updated_by": row.updated_by if row is not None else None,
        "updated_at": row.updated_at.isoformat() if row is not None and row.updated_at else None,
    }
    if spec.kind == "text":
        item["value"] = current
    elif spec.kind == "bool":
        item["value"] = current == "true"
    elif configured:
        item["hint"] = _secret_hint(spec, current)
    return item


def describe_groups(session: Session) -> list[dict[str, Any]]:
    rows = {row.key: row for row in session.scalars(select(AppSetting)).all()}
    groups: list[dict[str, Any]] = []
    for group in GROUPS:
        items = [describe_item(spec, rows.get(spec.key)) for spec in REGISTRY if spec.group == group["id"]]
        groups.append({**group, "items": items})
    return groups


TELEGRAM_ROLE_PERMISSIONS_KEY = "telegram.role_permissions"
TELEGRAM_COMMAND_MENUS_KEY = "telegram.command_menus"

TELEGRAM_PERMISSION_DEFINITIONS: list[dict[str, Any]] = [
    {"key": "cmd_start_menu", "label": "Mở hướng dẫn & Menu nút bấm (/start, /menu)", "category": "Lệnh Bot"},
    {"key": "cmd_myid_private", "label": "Lấy Chat ID & Username ở chat riêng (/myid)", "category": "Lệnh Bot"},
    {"key": "cmd_balance", "label": "Xem chi tiêu, số dư & ngày cập nhật Sheet (/balance)", "category": "Lệnh Bot"},
    {"key": "cmd_accounts", "label": "Xem số lượng & danh sách TKQC LIVE (/accounts)", "category": "Lệnh Bot"},
    {"key": "cmd_nap", "label": "Lấy thông tin nạp tiền & ảnh VietQR (/nap)", "category": "Lệnh Bot"},
    {"key": "cmd_stopads", "label": "Tắt khẩn cấp toàn bộ chiến dịch đang chạy (/stopads)", "category": "Lệnh Bot"},
    {"key": "inbound_inbox", "label": "Gửi tin nhắn text thường lên Hộp thư Dashboard", "category": "Tương tác"},
    {"key": "partner_leader_bill", "label": "Leader Team gửi ảnh bill / TXID trong Group chờ duyệt", "category": "Tương tác"},
    {"key": "daily_budget_report", "label": "Nhận báo cáo ngân sách hàng ngày 5 dòng", "category": "Thông báo"},
    {"key": "low_balance_reminder", "label": "Nhận nhắc nạp tiền kèm TRC20 & Ngân hàng", "category": "Thông báo"},
    {"key": "customer_ad_account_alerts", "label": "Nhận thông báo biến động TKQC tức thì (Cấp mới / DIE)", "category": "Thông báo"},
    {"key": "staff_risk_alerts", "label": "Xem cảnh báo TKQC DIE / Rủi ro / Tiền trôi theo phạm vi", "category": "Nội bộ"},
    {"key": "admin_new_camp_alerts", "label": "Nhận cảnh báo Set Ads mới / Chống set trộm + nút Tạm dừng", "category": "Quản trị"},
    {"key": "admin_treasury_and_broadcast", "label": "Xem quỹ Binance/PingPong/TRON & Gửi Broadcast", "category": "Quản trị"},
    {"key": "cmd_extension_download", "label": "Tải Extension & Lấy Key (/ext)", "category": "Lệnh tương tác"},
]

TELEGRAM_ROLES = ("admin", "staff", "customer_linked", "customer_guest")

_DEFAULT_ROLE_PERMISSIONS: dict[str, dict[str, bool]] = {
    "admin": {
        "cmd_start_menu": True,
        "cmd_myid_private": True,
        "cmd_balance": True,
        "cmd_accounts": True,
        "cmd_nap": True,
        "cmd_stopads": True,
        "inbound_inbox": False,
        "partner_leader_bill": True,
        "daily_budget_report": False,
        "low_balance_reminder": False,
        "customer_ad_account_alerts": False,
        "staff_risk_alerts": True,
        "admin_new_camp_alerts": True,
        "admin_treasury_and_broadcast": True,
        "cmd_extension_download": True,
    },
    "staff": {
        "cmd_start_menu": True,
        "cmd_myid_private": True,
        "cmd_balance": True,
        "cmd_accounts": True,
        "cmd_nap": False,
        "cmd_stopads": False,
        "inbound_inbox": False,
        "partner_leader_bill": True,
        "daily_budget_report": False,
        "low_balance_reminder": False,
        "customer_ad_account_alerts": False,
        "staff_risk_alerts": True,
        "admin_new_camp_alerts": False,
        "admin_treasury_and_broadcast": False,
        "cmd_extension_download": True,
    },
    "customer_linked": {
        "cmd_start_menu": True,
        "cmd_myid_private": True,
        "cmd_balance": True,
        "cmd_accounts": True,
        "cmd_nap": True,
        "cmd_stopads": True,
        "inbound_inbox": True,
        "partner_leader_bill": True,
        "daily_budget_report": True,
        "low_balance_reminder": True,
        "customer_ad_account_alerts": True,
        "staff_risk_alerts": False,
        "admin_new_camp_alerts": False,
        "admin_treasury_and_broadcast": False,
        "cmd_extension_download": True,
    },
    "customer_guest": {
        "cmd_start_menu": True,
        "cmd_myid_private": True,
        "cmd_balance": False,
        "cmd_accounts": False,
        "cmd_nap": False,
        "cmd_stopads": False,
        "inbound_inbox": True,
        "partner_leader_bill": False,
        "daily_budget_report": False,
        "low_balance_reminder": False,
        "customer_ad_account_alerts": False,
        "staff_risk_alerts": False,
        "admin_new_camp_alerts": False,
        "admin_treasury_and_broadcast": False,
        "cmd_extension_download": False,
    },
}

_ADMIN_ALWAYS_ON = {
    "cmd_start_menu",
    "cmd_myid_private",
    "cmd_balance",
    "cmd_accounts",
    "staff_risk_alerts",
    "admin_new_camp_alerts",
    "admin_treasury_and_broadcast",
    "cmd_extension_download",
}
_STAFF_FORBIDDEN = {"admin_new_camp_alerts", "admin_treasury_and_broadcast"}
_CUSTOMER_LINKED_FORBIDDEN = {"staff_risk_alerts", "admin_new_camp_alerts", "admin_treasury_and_broadcast"}
_CUSTOMER_GUEST_FORBIDDEN = {
    "cmd_balance",
    "cmd_accounts",
    "cmd_nap",
    "cmd_stopads",
    "partner_leader_bill",
    "daily_budget_report",
    "low_balance_reminder",
    "customer_ad_account_alerts",
    "staff_risk_alerts",
    "admin_new_camp_alerts",
    "admin_treasury_and_broadcast",
    "cmd_extension_download",
}


def _sanitize_role_permissions(raw: Optional[dict[str, Any]]) -> dict[str, dict[str, bool]]:
    result: dict[str, dict[str, bool]] = {}
    src = raw if isinstance(raw, dict) else {}
    for role in TELEGRAM_ROLES:
        defaults = _DEFAULT_ROLE_PERMISSIONS[role]
        role_raw = src.get(role) if isinstance(src.get(role), dict) else {}
        clean_role: dict[str, bool] = {}
        for item in TELEGRAM_PERMISSION_DEFINITIONS:
            key = item["key"]
            val = bool(role_raw.get(key, defaults[key]))
            if role == "admin" and key in _ADMIN_ALWAYS_ON:
                val = True
            elif role == "staff" and key in _STAFF_FORBIDDEN:
                val = False
            elif role == "customer_linked" and key in _CUSTOMER_LINKED_FORBIDDEN:
                val = False
            elif role == "customer_guest" and key in _CUSTOMER_GUEST_FORBIDDEN:
                val = False
            clean_role[key] = val
        result[role] = clean_role
    return result


def get_telegram_role_permissions(session: Session) -> dict[str, Any]:
    """Đọc ma trận cấu hình quyền Telegram Bot cho 4 nhóm vai trò."""
    import json

    token = session.scalar(
        select(AppSetting.encrypted_value).where(AppSetting.key == TELEGRAM_ROLE_PERMISSIONS_KEY)
    )
    parsed: Optional[dict[str, Any]] = None
    if token is not None:
        try:
            loaded = json.loads(_decrypt(token))
            if isinstance(loaded, dict):
                parsed = loaded
        except Exception:
            parsed = None
    return {
        "permissions": _sanitize_role_permissions(parsed),
        "definitions": TELEGRAM_PERMISSION_DEFINITIONS,
        "locked_rules": {
            "admin": sorted(_ADMIN_ALWAYS_ON),
            "staff_forbidden": sorted(_STAFF_FORBIDDEN),
            "customer_linked_forbidden": sorted(_CUSTOMER_LINKED_FORBIDDEN),
            "customer_guest_forbidden": sorted(_CUSTOMER_GUEST_FORBIDDEN),
        },
    }


def save_telegram_role_permissions(
    session: Session,
    permissions: dict[str, Any],
    updated_by: str = "admin",
) -> dict[str, Any]:
    import json

    sanitized = _sanitize_role_permissions(permissions)
    token = _encrypt(json.dumps(sanitized))
    row = session.get(AppSetting, TELEGRAM_ROLE_PERMISSIONS_KEY)
    if row is None:
        session.add(AppSetting(key=TELEGRAM_ROLE_PERMISSIONS_KEY, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    session.flush()
    return get_telegram_role_permissions(session)


def is_telegram_role_permitted(session: Session, role: str, permission_key: str) -> bool:
    """Kiểm tra nhanh vai trò Telegram hiện tại có được phép dùng tính năng hay không."""
    cfg = get_telegram_role_permissions(session)
    role_map = (cfg.get("permissions") or {}).get(role) or {}
    return bool(role_map.get(permission_key, False))


TELEGRAM_COMMAND_SCOPES = ("private_customer", "group", "staff", "admin")

_DEFAULT_COMMAND_MENUS: dict[str, list[dict[str, Any]]] = {
    "private_customer": [
        {"command": "start", "description": "Bắt đầu / Xem hướng dẫn kết nối tài khoản", "enabled": True},
        {"command": "menu", "description": "Hiện các nút chức năng", "enabled": True},
        {"command": "myid", "description": "Lấy Chat ID và Username Telegram của bạn", "enabled": True},
        {"command": "balance", "description": "Kiểm tra ngân sách còn lại & ngày cập nhật Sheet", "enabled": True},
        {"command": "accounts", "description": "Số account còn live được gán cho bạn", "enabled": True},
        {"command": "nap", "description": "Lấy thông tin nạp tiền & ảnh VietQR", "enabled": True},
        {"command": "stopads", "description": "Tắt khẩn cấp toàn bộ quảng cáo đang chạy", "enabled": True},
        {"command": "ext", "description": "Tải Extension ADS & Lấy Key cá nhân", "enabled": True},
    ],
    "group": [{"command": "menu", "description": "Mở nút chức năng", "enabled": True}],
    "staff": [
        {"command": "menu", "description": "Mở bảng nút chức năng nhân viên", "enabled": True},
        {"command": "sync_group", "description": "Đồng bộ nhóm hiện tại về Admin", "enabled": True},
        {"command": "myid", "description": "Xem Chat ID và Username Telegram", "enabled": True},
        {"command": "ext", "description": "Tải Extension ADS & Lấy Key cá nhân", "enabled": True},
    ],
    "admin": [
        {"command": "menu", "description": "Mở bảng nút chức năng Admin", "enabled": True},
        {"command": "unsynced", "description": "Danh sách thành viên chưa đồng bộ", "enabled": True},
        {"command": "next_remind", "description": "Nhắc người tiếp theo trong hàng đợi", "enabled": True},
        {"command": "sync_group", "description": "Đồng bộ nhóm hiện tại", "enabled": True},
        {"command": "start", "description": "Bắt đầu & kiểm tra kết nối", "enabled": True},
        {"command": "myid", "description": "Xem Chat ID và Username Telegram", "enabled": True},
        {"command": "balance", "description": "Tra cứu ngân sách & Sheet", "enabled": True},
        {"command": "accounts", "description": "Danh sách TKQC live", "enabled": True},
        {"command": "nap", "description": "Thông tin nạp tiền & VietQR", "enabled": True},
        {"command": "stopads", "description": "Tắt khẩn cấp quảng cáo", "enabled": True},
        {"command": "ext", "description": "Tải Extension ADS & Lấy Key cá nhân", "enabled": True},
    ],
}


def _sanitize_command_menus(raw: Optional[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    import re

    src = raw if isinstance(raw, dict) else {}
    out: dict[str, list[dict[str, Any]]] = {}
    for scope in TELEGRAM_COMMAND_SCOPES:
        items_raw = src.get(scope)
        if not isinstance(items_raw, list):
            out[scope] = [dict(x) for x in _DEFAULT_COMMAND_MENUS[scope]]
            continue
        seen: set[str] = set()
        clean_items: list[dict[str, Any]] = []
        for entry in items_raw:
            if not isinstance(entry, dict):
                continue
            cmd = str(entry.get("command") or "").strip().lstrip("/").lower()
            cmd = re.sub(r"[^a-z0-9_]", "", cmd)[:32]
            if not cmd or cmd in seen:
                continue
            desc = str(entry.get("description") or "").strip()[:256] or f"Lệnh /{cmd}"
            seen.add(cmd)
            clean_items.append({
                "command": cmd,
                "description": desc,
                "enabled": bool(entry.get("enabled", True)),
            })
        out[scope] = clean_items
    return out


def get_telegram_command_menus(session: Session) -> dict[str, list[dict[str, Any]]]:
    """Đọc cấu hình Menu Lệnh Telegram cho 4 nhóm scope."""
    import json

    token = session.scalar(
        select(AppSetting.encrypted_value).where(AppSetting.key == TELEGRAM_COMMAND_MENUS_KEY)
    )
    parsed: Optional[dict[str, Any]] = None
    if token is not None:
        try:
            loaded = json.loads(_decrypt(token))
            if isinstance(loaded, dict):
                parsed = loaded
        except Exception:
            parsed = None
    return _sanitize_command_menus(parsed)


def save_telegram_command_menus(
    session: Session,
    menus: dict[str, Any],
    updated_by: str = "admin",
) -> dict[str, list[dict[str, Any]]]:
    import json

    sanitized = _sanitize_command_menus(menus)
    token = _encrypt(json.dumps(sanitized))
    row = session.get(AppSetting, TELEGRAM_COMMAND_MENUS_KEY)
    if row is None:
        session.add(AppSetting(key=TELEGRAM_COMMAND_MENUS_KEY, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    session.flush()
    return sanitized


BRIDGE_SYNC_TOKEN_KEY = "BRIDGE_SYNC_TOKEN"


def _generate_bridge_token() -> str:
    return f"adsos_br_{secrets.token_urlsafe(24)}"


def get_bridge_sync_token(session: Session) -> str:
    """Đọc VIA Bridge Token (tự sinh & lưu mã hóa Fernet nếu chưa có)."""
    row = session.get(AppSetting, BRIDGE_SYNC_TOKEN_KEY)
    if row is not None:
        try:
            val = _decrypt(row.encrypted_value).strip()
            if val:
                return val
        except Exception:
            pass
    new_tok = _generate_bridge_token()
    enc = _encrypt(new_tok)
    if row is None:
        session.add(AppSetting(key=BRIDGE_SYNC_TOKEN_KEY, encrypted_value=enc, updated_by="system"))
    else:
        row.encrypted_value = enc
        row.updated_by = "system"
    session.commit()
    return new_tok


def reset_bridge_sync_token(session: Session, updated_by: str = "admin") -> str:
    """Tạo mới VIA Bridge Token và vô hiệu hóa token cũ."""
    new_tok = _generate_bridge_token()
    enc = _encrypt(new_tok)
    row = session.get(AppSetting, BRIDGE_SYNC_TOKEN_KEY)
    if row is None:
        session.add(AppSetting(key=BRIDGE_SYNC_TOKEN_KEY, encrypted_value=enc, updated_by=updated_by))
    else:
        row.encrypted_value = enc
        row.updated_by = updated_by
    session.commit()
    return new_tok


def verify_bridge_sync_token(session: Session, candidate: str | None) -> bool:
    """Kiểm tra an toàn constant-time với VIA Bridge Token đang lưu."""
    cand = str(candidate or "").strip()
    if not cand:
        return False
    row = session.get(AppSetting, BRIDGE_SYNC_TOKEN_KEY)
    if row is None:
        return False
    try:
        expected = _decrypt(row.encrypted_value).strip()
    except Exception:
        return False
    if not expected:
        return False
    return hmac.compare_digest(cand, expected)


EXTENSION_DISTRIBUTION_KEY = "EXTENSION_DISTRIBUTION"


def _read_manifest_bridge_version() -> str:
    from app.core.extension_bundle import extension_version

    return extension_version() or "2.3.4"


def get_extension_distribution_config(session: Session) -> dict[str, Any]:
    """Đọc cấu hình phân phối Extension (.zip + version + cached Telegram file_id)."""
    default_ver = _read_manifest_bridge_version()
    out: dict[str, Any] = {
        "latest_bridge_version": default_ver,
        "cached_telegram_file_id": None,
        "cached_file_hash": None,
    }
    row = session.get(AppSetting, EXTENSION_DISTRIBUTION_KEY)
    if row is not None:
        try:
            loaded = json.loads(_decrypt(row.encrypted_value))
            if isinstance(loaded, dict):
                if loaded.get("latest_bridge_version"):
                    out["latest_bridge_version"] = str(loaded["latest_bridge_version"]).strip()
                if loaded.get("cached_telegram_file_id"):
                    out["cached_telegram_file_id"] = str(loaded["cached_telegram_file_id"]).strip()
                if loaded.get("cached_file_hash"):
                    out["cached_file_hash"] = str(loaded["cached_file_hash"]).strip()
        except Exception:
            pass
    # Luôn ưu tiên version mới nhất từ manifest nếu manifest mới hơn
    out["latest_bridge_version"] = default_ver or out["latest_bridge_version"]
    return out


def save_extension_distribution_config(
    session: Session,
    data: dict[str, Any],
    updated_by: str = "system",
) -> dict[str, Any]:
    current = get_extension_distribution_config(session)
    merged = {
        "latest_bridge_version": str(data.get("latest_bridge_version") or current["latest_bridge_version"]).strip(),
        "cached_telegram_file_id": data.get("cached_telegram_file_id", current.get("cached_telegram_file_id")),
        "cached_file_hash": data.get("cached_file_hash", current.get("cached_file_hash")),
    }
    token = _encrypt(json.dumps(merged))
    row = session.get(AppSetting, EXTENSION_DISTRIBUTION_KEY)
    if row is None:
        session.add(AppSetting(key=EXTENSION_DISTRIBUTION_KEY, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    session.commit()
    return merged


DEFAULT_FX_RATES: dict[str, float] = {
    "USD": 25450,
    "EUR": 27200,
    "GBP": 32100,
    "THB": 740,
    "INR": 300,
    "AUD": 16500,
    "SGD": 18900,
    "JPY": 168,
    "CAD": 18100,
    "MYR": 5700,
    "IDR": 1.6,
    "PHP": 435,
    "KRW": 18.2,
    "TWD": 780,
}
UI_PREFERENCES_KEY_PREFIX = "UI_PREFERENCES:"
GLOBAL_FX_RATES_KEY = "UI_GLOBAL_FX_RATES"


def ui_preferences_key(user_key: str) -> str:
    key = f"{UI_PREFERENCES_KEY_PREFIX}{user_key}"
    return key if len(key) <= 64 else hashed_setting_key(UI_PREFERENCES_KEY_PREFIX, user_key)


def get_fx_rates(session: Session) -> dict[str, float]:
    """Đọc tỷ giá quy đổi ngoại tệ -> VND (mặc định USD=25450, EUR=27200, GBP=32100, THB=740)."""
    rates = dict(DEFAULT_FX_RATES)
    row = session.get(AppSetting, GLOBAL_FX_RATES_KEY)
    if row is not None and row.encrypted_value:
        try:
            loaded = json.loads(_decrypt(row.encrypted_value))
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    code = str(k or "").strip().upper()
                    if not code or code == "VND":
                        continue
                    try:
                        num = float(v)
                        if num > 0:
                            rates[code] = num
                    except (ValueError, TypeError):
                        pass
        except Exception:
            pass
    return rates


def get_ui_preferences(session: Session, user_key: str = "default") -> dict[str, Any]:
    """Đọc tùy chọn UI bền vững của người dùng (tiền tệ, ngày/tháng, bộ lọc, tỷ giá)."""
    out: dict[str, Any] = {
        "display_currency": "VND",
        "fx_rates": get_fx_rates(session),
        "dashboard_date": "",
        "customers_month": "",
        "staff_month": "",
        "filters": {},
    }
    row = session.get(AppSetting, ui_preferences_key(user_key))
    if row is None and len(f"{UI_PREFERENCES_KEY_PREFIX}{user_key}") > 64:
        row = session.get(AppSetting, f"{UI_PREFERENCES_KEY_PREFIX}{user_key}")
    if row is not None and row.encrypted_value:
        try:
            loaded = json.loads(_decrypt(row.encrypted_value))
            if isinstance(loaded, dict):
                if loaded.get("display_currency") in ("VND", "USD"):
                    out["display_currency"] = loaded["display_currency"]
                for field in ("dashboard_date", "customers_month", "staff_month"):
                    if isinstance(loaded.get(field), str):
                        out[field] = loaded[field].strip()
                if isinstance(loaded.get("filters"), dict):
                    out["filters"] = loaded["filters"]
        except Exception:
            pass
    return out


def update_ui_preferences(
    session: Session,
    patch: dict[str, Any],
    *,
    user_key: str = "default",
    updated_by: str = "admin",
) -> dict[str, Any]:
    """Cập nhật tùy chọn UI bền vững (tiền tệ, ngày/tháng, bộ lọc, tỷ giá)."""
    current = get_ui_preferences(session, user_key=user_key)
    if patch.get("display_currency") in ("VND", "USD"):
        current["display_currency"] = patch["display_currency"]
    for field in ("dashboard_date", "customers_month", "staff_month"):
        if field in patch and patch[field] is not None:
            current[field] = str(patch[field]).strip()
    if isinstance(patch.get("filters"), dict):
        merged_filters = dict(current.get("filters") or {})
        merged_filters.update(patch["filters"])
        current["filters"] = merged_filters

    if isinstance(patch.get("fx_rates"), dict):
        new_rates = get_fx_rates(session)
        for k, v in patch["fx_rates"].items():
            code = str(k or "").strip().upper()
            if not code or code == "VND":
                continue
            try:
                num = float(v)
                if num > 0:
                    new_rates[code] = num
            except (ValueError, TypeError):
                pass
        fx_token = _encrypt(json.dumps(new_rates))
        fx_row = session.get(AppSetting, GLOBAL_FX_RATES_KEY)
        if fx_row is None:
            session.add(AppSetting(key=GLOBAL_FX_RATES_KEY, encrypted_value=fx_token, updated_by=updated_by))
        else:
            fx_row.encrypted_value = fx_token
            fx_row.updated_by = updated_by
        current["fx_rates"] = new_rates

    pref_payload = {
        "display_currency": current["display_currency"],
        "dashboard_date": current["dashboard_date"],
        "customers_month": current["customers_month"],
        "staff_month": current["staff_month"],
        "filters": current["filters"],
    }
    pref_key = ui_preferences_key(user_key)
    token = _encrypt(json.dumps(pref_payload))
    row = session.get(AppSetting, pref_key)
    if row is None:
        session.add(AppSetting(key=pref_key, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    session.commit()
    return current


FX_RATES_BY_MONTH_KEY = "UI_FX_RATES_BY_MONTH"
CUSTOMER_FEE_BY_MONTH_KEY = "UI_CUSTOMER_FEE_BY_MONTH"


def _load_monthly_dict(session: Session, key: str) -> dict[str, dict[str, Any]]:
    row = session.get(AppSetting, key)
    if row is not None and row.encrypted_value:
        try:
            loaded = json.loads(_decrypt(row.encrypted_value))
            if isinstance(loaded, dict):
                return {str(k): v for k, v in loaded.items() if isinstance(v, dict)}
        except Exception:
            pass
    return {}


def _save_monthly_dict(session: Session, key: str, payload: dict[str, dict[str, Any]], updated_by: str = "admin") -> None:
    token = _encrypt(json.dumps(payload))
    row = session.get(AppSetting, key)
    if row is None:
        session.add(AppSetting(key=key, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    session.commit()


def get_fx_rates_for_month(session: Session, month: str) -> dict[str, float]:
    """Đọc tỷ giá quy đổi cho tháng YYYY-MM (fallback tỷ giá toàn cục/mặc định)."""
    rates = get_fx_rates(session)
    by_month = _load_monthly_dict(session, FX_RATES_BY_MONTH_KEY)
    month_entry = by_month.get(str(month or "").strip())
    if isinstance(month_entry, dict):
        for k, v in month_entry.items():
            code = str(k or "").strip().upper()
            if not code or code == "VND":
                continue
            try:
                num = float(v)
                if num > 0:
                    rates[code] = num
            except (ValueError, TypeError):
                pass
    return rates


def set_fx_rates_for_month(
    session: Session,
    month: str,
    rates: dict[str, Any],
    *,
    updated_by: str = "admin",
) -> dict[str, float]:
    """Lưu tỷ giá quy đổi riêng cho tháng YYYY-MM mà không ảnh hưởng các tháng khác."""
    clean_month = str(month or "").strip()
    by_month = _load_monthly_dict(session, FX_RATES_BY_MONTH_KEY)
    base = get_fx_rates_for_month(session, clean_month)
    for k, v in rates.items():
        code = str(k or "").strip().upper()
        if not code or code == "VND":
            continue
        try:
            num = float(v)
            if num > 0:
                base[code] = num
        except (ValueError, TypeError):
            pass
    by_month[clean_month] = base
    _save_monthly_dict(session, FX_RATES_BY_MONTH_KEY, by_month, updated_by=updated_by)
    return base


def get_customer_fee_for_month(
    session: Session,
    customer_id: int,
    month: str,
    default_fee_rate: Any = "0.04",
) -> Decimal:
    """Đọc % phí dịch vụ của khách hàng trong tháng YYYY-MM (fallback Customer.fee_rate)."""
    by_month = _load_monthly_dict(session, CUSTOMER_FEE_BY_MONTH_KEY)
    month_entry = by_month.get(str(month or "").strip())
    if isinstance(month_entry, dict):
        raw = month_entry.get(str(customer_id))
        if raw is not None:
            try:
                return Decimal(str(raw))
            except Exception:
                pass
    try:
        return Decimal(str(default_fee_rate if default_fee_rate is not None else "0.04"))
    except Exception:
        return Decimal("0.04")


def set_customer_fee_for_month(
    session: Session,
    customer_id: int,
    month: str,
    fee_rate: Decimal,
    *,
    updated_by: str = "admin",
) -> Decimal:
    """Lưu % phí dịch vụ riêng cho khách hàng trong tháng YYYY-MM."""
    clean_month = str(month or "").strip()
    by_month = _load_monthly_dict(session, CUSTOMER_FEE_BY_MONTH_KEY)
    month_entry = dict(by_month.get(clean_month) or {})
    month_entry[str(customer_id)] = str(fee_rate)
    by_month[clean_month] = month_entry
    _save_monthly_dict(session, CUSTOMER_FEE_BY_MONTH_KEY, by_month, updated_by=updated_by)
    return fee_rate


AI_PROVIDERS_CONFIG_KEY = "ai_providers_config"
SUPPORTED_AI_PROVIDERS = ("gemini", "openai", "anthropic", "openai_compatible")


def mask_api_key(raw_key: Any) -> str:
    text = str(raw_key or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}...{text[-4:]}"


def get_ai_providers_config(session: Session, *, include_secrets: bool = False) -> list[dict[str, Any]]:
    """Đọc danh sách cấu hình Multi-AI Provider từ app_settings (mã hóa Fernet)."""
    row = session.get(AppSetting, AI_PROVIDERS_CONFIG_KEY)
    items: list[dict[str, Any]] = []
    if row is not None and row.encrypted_value:
        try:
            loaded = json.loads(_decrypt(row.encrypted_value))
            if isinstance(loaded, list):
                items = [x for x in loaded if isinstance(x, dict)]
        except Exception:
            items = []

    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        raw_key = str(item.get("api_key") or "").strip()
        entry: dict[str, Any] = {
            "id": str(item.get("id") or f"ai_{idx + 1}"),
            "label": str(item.get("label") or item.get("model") or item.get("provider") or f"AI #{idx + 1}").strip(),
            "provider": str(item.get("provider") or "gemini").strip().lower(),
            "model": str(item.get("model") or "").strip(),
            "base_url": str(item.get("base_url") or "").strip(),
            "enabled": bool(item.get("enabled", True)),
            "priority": int(item.get("priority", idx + 1)),
            "has_api_key": bool(raw_key),
            "api_key_masked": mask_api_key(raw_key),
        }
        if include_secrets:
            entry["api_key"] = raw_key
        normalized.append(entry)

    normalized.sort(key=lambda x: (x["priority"], x["id"]))
    return normalized


def set_ai_providers_config(
    session: Session,
    profiles: list[dict[str, Any]],
    *,
    updated_by: str = "admin",
) -> list[dict[str, Any]]:
    """Lưu danh sách cấu hình Multi-AI Provider mã hóa Fernet, giữ nguyên key cũ nếu UI gửi bản mask/trống."""
    import uuid

    existing_by_id = {
        item["id"]: item
        for item in get_ai_providers_config(session, include_secrets=True)
    }
    to_save: list[dict[str, Any]] = []
    for idx, item in enumerate(profiles):
        if not isinstance(item, dict):
            continue
        p_type = str(item.get("provider") or "gemini").strip().lower()
        if p_type not in SUPPORTED_AI_PROVIDERS:
            raise AppSettingsError(f"Nhà cung cấp AI không hợp lệ: {p_type}")
        pid = str(item.get("id") or "").strip() or f"ai_{uuid.uuid4().hex[:8]}"
        incoming_key = str(item.get("api_key") or "").strip()
        prev_key = str((existing_by_id.get(pid) or {}).get("api_key") or "").strip()
        # Nếu UI gửi rỗng hoặc bản mask ("..."), giữ nguyên key đã lưu trước đó
        if not incoming_key or ("..." in incoming_key and prev_key and incoming_key == mask_api_key(prev_key)):
            resolved_key = prev_key
        else:
            resolved_key = incoming_key

        to_save.append({
            "id": pid,
            "label": str(item.get("label") or item.get("model") or p_type).strip()[:100],
            "provider": p_type,
            "model": str(item.get("model") or "").strip()[:120],
            "api_key": resolved_key,
            "base_url": str(item.get("base_url") or "").strip()[:300],
            "enabled": bool(item.get("enabled", True)),
            "priority": int(item.get("priority", idx + 1)),
        })

    token = _encrypt(json.dumps(to_save, ensure_ascii=False))
    row = session.get(AppSetting, AI_PROVIDERS_CONFIG_KEY)
    if row is None:
        session.add(AppSetting(key=AI_PROVIDERS_CONFIG_KEY, encrypted_value=token, updated_by=updated_by))
    else:
        row.encrypted_value = token
        row.updated_by = updated_by
    session.commit()
    return get_ai_providers_config(session, include_secrets=False)
