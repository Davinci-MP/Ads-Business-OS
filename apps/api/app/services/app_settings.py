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

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.google_service_account import SERVICE_ACCOUNT_DECRYPT_ERROR, _parse_service_account_json
from app.models.app_setting import AppSetting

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
        _pattern("Tên model", r"[A-Za-z0-9._-]{3,64}", "chữ, số, chấm, gạch"), "gemini-3-flash-preview",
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


def get_telegram_daily_report_config(session: Session) -> dict[str, Any]:
    """Đọc cấu hình gửi báo cáo ngân sách hàng ngày cho khách hàng (enabled, send_time HH:MM)."""
    import json

    default = {"enabled": False, "send_time": "09:30"}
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
        return {"enabled": bool(parsed.get("enabled", False)), "send_time": send_time}
    except Exception:
        return default


def save_telegram_daily_report_config(session: Session, *, enabled: bool, send_time: str) -> dict[str, Any]:
    import json
    import re

    clean_time = send_time.strip()
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clean_time):
        raise AppSettingsError("Giờ gửi phải theo định dạng HH:MM (00:00 - 23:59).")
    payload = {"enabled": bool(enabled), "send_time": clean_time}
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
