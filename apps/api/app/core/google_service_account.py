"""Parse Google service account configuration without exposing credential contents."""

import base64
import binascii
import json
import re
from pathlib import Path
from typing import Any

SERVICE_ACCOUNT_DECRYPT_ERROR = "Không giải mã được Service Account JSON — kiểm tra ADSOS_EXCHANGE_MASTER_KEY"
_INVALID_JSON = "Không đọc được Service Account JSON — kiểm tra nội dung file khóa từ Google Cloud"


class ServiceAccountConfigError(ValueError):
    """An actionable credential error safe to display without the supplied value."""


def _parse_service_account_json(raw: str) -> dict[str, Any]:
    text = raw.strip().lstrip("\ufeff").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        unwrapped = text[1:-1]
        if text.startswith('"'):
            try:
                unwrapped = json.loads(text)
            except json.JSONDecodeError:
                pass
        text = unwrapped.strip().lstrip("\ufeff").strip()
    if not text:
        raise ServiceAccountConfigError("Service Account JSON không được để trống")
    if text.startswith("gAAAAAB"):
        raise ServiceAccountConfigError(SERVICE_ACCOUNT_DECRYPT_ERROR)

    try:
        info = json.loads(text)
    except json.JSONDecodeError:
        try:
            info = json.loads(text, strict=False)
        except json.JSONDecodeError:
            encoded = "".join(text.split())
            if not re.fullmatch(r"[A-Za-z0-9+/_-]+={0,2}", encoded):
                raise ServiceAccountConfigError(_INVALID_JSON) from None
            try:
                encoded += "=" * (-len(encoded) % 4)
                decoded = base64.b64decode(encoded, altchars=b"-_", validate=True).decode("utf-8-sig")
                info = json.loads(decoded.strip(), strict=False)
            except (binascii.Error, UnicodeError, json.JSONDecodeError):
                raise ServiceAccountConfigError(_INVALID_JSON) from None

    if not isinstance(info, dict):
        raise ServiceAccountConfigError("Service Account JSON phải là một đối tượng JSON")
    if isinstance(info.get("private_key"), str):
        info["private_key"] = re.sub(r"\\(?:r\\n|n|\r?\n)", "\n", info["private_key"])
    return info


def read_service_account_file(file_path: str) -> dict[str, Any]:
    try:
        raw = Path(file_path).read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        raise ServiceAccountConfigError("Service Account JSON không đọc được từ file — kiểm tra đường dẫn và mã hóa UTF-8") from None
    return _parse_service_account_json(raw)


def load_service_account_info(file_path: str, raw: str, fallback_file: str = "") -> dict[str, Any] | None:
    if file_path:
        return read_service_account_file(file_path)
    if raw:
        return _parse_service_account_json(raw)
    if fallback_file:
        return read_service_account_file(fallback_file)
    return None
