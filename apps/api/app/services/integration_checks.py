"""Kiểm tra kết nối từng tích hợp và trạng thái các biến nền (chỉ đọc, không lộ bí mật)."""

from __future__ import annotations

import os
import re
from typing import Any, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.connectors.sheets import GOOGLE_APP_CREDENTIALS_ENV, SERVICE_ACCOUNT_FILE_ENV, SERVICE_ACCOUNT_JSON_ENV
from app.core.google_service_account import SERVICE_ACCOUNT_DECRYPT_ERROR, load_service_account_info
from app.models.app_setting import AppSetting
from app.models.staff import KNOWN_DEFAULT_ADMIN_PASSWORD, StaffUser, verify_password
from app.services.app_settings import AppSettingsError, GOOGLE_SERVICE_ACCOUNT_KEY, SPEC_BY_KEY, _facebook_redirect, _fernet, describe_item

_TIMEOUT = 15.0


def _safe(text: Any, limit: int = 240) -> str:
    """Cắt ngắn và che mọi chuỗi giống khóa/token trước khi trả về giao diện."""
    cleaned = re.sub(r"[A-Za-z0-9_\-]{32,}", "[đã ẩn]", str(text or "")).strip()
    return cleaned[:limit]


def _result(ok: bool, message: str, **details: Any) -> dict[str, Any]:
    return {"ok": ok, "message": message, "details": details}


def _client(transport: Optional[httpx.BaseTransport]) -> httpx.Client:
    return httpx.Client(timeout=_TIMEOUT, transport=transport)


# --------------------------------------------------------------------- từng nhóm
def check_facebook(transport: Optional[httpx.BaseTransport] = None) -> dict[str, Any]:
    app_id = (settings.facebook_app_id or "").strip()
    secret = (settings.facebook_app_secret or "").strip()
    redirect = (settings.facebook_redirect_uri or "").strip()
    missing = [name for name, value in (("App ID", app_id), ("App Secret", secret), ("Redirect URI", redirect)) if not value]
    if missing:
        return _result(False, "Chưa nhập: " + ", ".join(missing))
    try:
        _facebook_redirect(redirect)
    except ValueError as exc:
        return _result(False, str(exc))
    try:
        with _client(transport) as client:
            response = client.get(
                f"https://graph.facebook.com/{settings.meta_api_version}/oauth/access_token",
                params={"client_id": app_id, "client_secret": secret, "grant_type": "client_credentials"},
            )
    except httpx.HTTPError as exc:
        return _result(False, f"Không kết nối được Meta ({type(exc).__name__})")
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code == 200 and isinstance(body, dict) and body.get("access_token"):
        return _result(
            True, "App ID và App Secret khớp nhau.", redirect_uri=redirect,
            reminder=f"Hãy chắc Valid OAuth Redirect URIs trong Meta App có đúng {redirect} và App Domains chứa tên miền API.",
        )
    error = body.get("error", {}) if isinstance(body, dict) else {}
    return _result(False, "Meta từ chối: " + (_safe(error.get("message")) or f"HTTP {response.status_code}"))


def _service_account_email() -> Optional[str]:
    try:
        info = load_service_account_info(
            os.environ.get(SERVICE_ACCOUNT_FILE_ENV, ""),
            os.environ.get(SERVICE_ACCOUNT_JSON_ENV, ""),
            os.environ.get(GOOGLE_APP_CREDENTIALS_ENV, ""),
        ) or {}
        return str(info.get("client_email") or "") or None
    except ValueError:
        return None


def check_google_sheets(session: Session | None = None) -> dict[str, Any]:
    from app.connectors.sheets import GoogleSheetsConnector

    if session is not None:
        stored = session.get(AppSetting, GOOGLE_SERVICE_ACCOUNT_KEY)
        if stored and describe_item(SPEC_BY_KEY[GOOGLE_SERVICE_ACCOUNT_KEY], stored)["source"] == "db_error":
            return _result(False, SERVICE_ACCOUNT_DECRYPT_ERROR)
    connector = GoogleSheetsConnector()
    if connector.mode == "mock":
        return _result(False, "Chưa đủ cấu hình: cần cả Service Account JSON và Bảng tính.")
    email = _service_account_email()
    try:
        tabs = connector.list_sheets()
    except Exception as exc:  # noqa: BLE001 - mọi lỗi API đều phải báo gọn cho người dùng
        hint = f" Hãy chia sẻ bảng tính cho {email} (quyền Người xem)." if email else ""
        return _result(False, f"Không đọc được bảng tính: {_safe(exc)}.{hint}", service_account_email=email)
    return _result(True, f"Đọc được bảng tính ({len(tabs)} tab).", service_account_email=email, tab_count=len(tabs))


def check_tron(session: Session, transport: Optional[httpx.BaseTransport] = None) -> dict[str, Any]:
    from app.connectors.tron import TronAPIError, TronConnector
    from app.models.finance import UsdtWallet  # ví đã thêm qua trang Ví USDT (nếu có)

    address = (settings.tron_wallet_address or "").strip()
    if not address:
        wallet = session.scalar(select(UsdtWallet).limit(1))
        address = (wallet.wallet_address if wallet else "").strip()
    if not address:
        return _result(False, "Chưa có địa chỉ ví USDT.")
    try:
        balance = TronConnector(address, api_key=settings.tron_api_key or "", transport=transport).wallet_balance()
    except TronAPIError as exc:
        return _result(False, _safe(exc), wallet_address=address)
    return _result(True, f"Đọc được số dư USDT: {balance.get('balance')}.", wallet_address=address)


def check_ai(transport: Optional[httpx.BaseTransport] = None) -> dict[str, Any]:
    key = (settings.gemini_api_key or "").strip()
    if not key:
        return _result(False, "Chưa nhập Gemini API Key.")
    try:
        with _client(transport) as client:
            response = client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                params={"pageSize": 1}, headers={"x-goog-api-key": key},
            )
    except httpx.HTTPError as exc:
        return _result(False, f"Không kết nối được Google AI ({type(exc).__name__})")
    if response.status_code == 200:
        return _result(True, "Gemini API Key hợp lệ.", model=settings.gemini_model)
    if response.status_code in (400, 401, 403):
        return _result(False, "Google từ chối khóa (sai khóa hoặc chưa bật Generative Language API).")
    return _result(False, f"Google AI trả lỗi HTTP {response.status_code}.")


CHECKS = {"facebook", "google_sheets", "tron", "ai"}


def run_check(group: str, session: Session, transport: Optional[httpx.BaseTransport] = None) -> dict[str, Any]:
    if group == "facebook":
        return check_facebook(transport)
    if group == "google_sheets":
        return check_google_sheets(session)
    if group == "tron":
        return check_tron(session, transport)
    if group == "ai":
        return check_ai(transport)
    raise AppSettingsError("Nhóm này không có thao tác kiểm tra", 404)


# --------------------------------------------------------------------- biến nền
def _database_label() -> tuple[bool, str]:
    try:
        backend = make_url(settings.database_url).get_backend_name()
    except Exception:  # noqa: BLE001
        return False, "Không đọc được ADSOS_DATABASE_URL"
    if backend == "sqlite":
        return False, "SQLite — dữ liệu sẽ mất mỗi lần deploy; cần PostgreSQL"
    return True, "PostgreSQL" if backend == "postgresql" else backend


def bootstrap_status(session: Session) -> list[dict[str, Any]]:
    """Các biến nền còn phải đặt bằng env + cảnh báo bảo mật. Không trả giá trị nào."""
    items: list[dict[str, Any]] = []
    db_ok, db_text = _database_label()
    items.append({"id": "database", "label": "Cơ sở dữ liệu (ADSOS_DATABASE_URL)", "ok": db_ok, "detail": db_text})
    try:
        _fernet()
        key_ok, key_text = True, "Hợp lệ"
    except AppSettingsError as exc:
        key_ok, key_text = False, str(exc)
    items.append({"id": "master_key", "label": "Khóa mã hóa (ADSOS_EXCHANGE_MASTER_KEY)", "ok": key_ok, "detail": key_text})
    secret_ok = bool((settings.staff_auth_secret or "").strip() or session.get(AppSetting, "staff_auth_signing_secret"))
    items.append({
        "id": "staff_secret", "label": "Khóa ký đăng nhập (ADSOS_STAFF_AUTH_SECRET)", "ok": secret_ok,
        "detail": "Đã đặt" if secret_ok else "Chưa đặt — mọi người bị đăng xuất mỗi lần máy chủ khởi động lại",
    })
    items.append({"id": "app_env", "label": "Môi trường (APP_ENV)", "ok": None, "detail": settings.app_env})

    admin = session.scalar(select(StaffUser).where(StaffUser.username == "admin"))
    default_pw = bool(admin and admin.is_active and verify_password(admin.password_hash, KNOWN_DEFAULT_ADMIN_PASSWORD))
    items.append({
        "id": "admin_password", "label": "Mật khẩu tài khoản admin", "ok": not default_pw,
        "detail": "Đang dùng mật khẩu mặc định — hãy đổi ngay" if default_pw else "Đã đổi khỏi mặc định",
    })
    for flag_id, label, value in (
        ("meta_writes", "Ghi thật lên Meta (ADSOS_META_WRITES_ENABLED)", settings.meta_writes_enabled),
        ("sheets_writes", "Ghi thật vào Google Sheets (ADSOS_CUSTOMER_SHEETS_WRITES_ENABLED)", settings.customer_sheets_writes_enabled),
        ("internal_sheet_sync_writes", "Ghi đồng bộ vào Sheet nội bộ (ADSOS_INTERNAL_SHEET_SYNC_WRITES_ENABLED)",
         settings.internal_sheet_sync_writes_enabled),
    ):
        items.append({
            "id": flag_id, "label": label, "ok": None, "readonly": True,
            "detail": "BẬT" if value else "TẮT — chỉ đổi bằng biến môi trường, không qua form",
        })
    return items
