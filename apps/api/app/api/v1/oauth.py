"""OAuth 2.0 chính thức của Meta cho hồ sơ VIA."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.local_admin import require_local_admin_or_owner
from app.core.meta_proof import with_appsecret_proof
from app.core.security import require_owner
from app.connectors.meta_review import VERSION as REVIEW_VERSION
from app.db import get_db
from app.models.customer import utcnow
from app.models.via import ViaProfile
from app.services.meta_review import save_review_token

router = APIRouter(prefix="/oauth", tags=["meta-oauth"])
logger = logging.getLogger(__name__)

_OAUTH_SCOPES = ("ads_read", "business_management", "pages_show_list")
_REVIEW_SCOPES = (*_OAUTH_SCOPES, "public_profile", "email", "ads_management", "pages_read_engagement", "instagram_basic", "catalog_management")
_STATE_MAX_AGE_SECONDS = 600


async def get_oauth_http_client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(timeout=20.0) as client:
        yield client


def _require_oauth_config() -> None:
    if not all(
        value.strip()
        for value in (
            settings.facebook_app_id,
            settings.facebook_app_secret,
            settings.facebook_redirect_uri,
        )
    ):
        raise HTTPException(
            status_code=503,
            detail="Chưa cấu hình đầy đủ OAuth Meta ở máy chủ.",
        )


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _is_localhost_origin(origin: str) -> bool:
    host = (urlsplit(origin).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def _is_local_env() -> bool:
    return settings.app_env.strip().lower() in {"local", "development", "dev", "test"}


def _allowed_frontend_origins() -> set[str]:
    candidates = {
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        settings.frontend_url.strip().rstrip("/"),
        *(origin.strip().rstrip("/") for origin in settings.oauth_frontend_origins.split(",")),
        *(origin.strip().rstrip("/") for origin in settings.exchange_ui_origins.split(",")),
    }
    return {
        origin
        for origin in candidates
        if origin and urlsplit(origin).scheme in {"http", "https"} and urlsplit(origin).netloc
    }


def _default_frontend_origin() -> str:
    """Origin mặc định khi request không mang Origin hợp lệ: ưu tiên FRONTEND_URL,
    nhưng KHÔNG BAO GIỜ fallback về localhost khi đang ở môi trường production."""
    allowed = _allowed_frontend_origins()
    configured = settings.frontend_url.strip().rstrip("/")
    if not _is_local_env() and _is_localhost_origin(configured):
        # Production nhưng FRONTEND_URL chưa trỏ domain thật → chọn origin https thật đầu tiên.
        production = sorted(o for o in allowed if not _is_localhost_origin(o))
        if production:
            return production[0]
    if configured and urlsplit(configured).netloc:
        return configured
    return sorted(allowed)[0] if allowed else "http://localhost:3000"


def _frontend_origin(request: Request) -> str:
    allowed = _allowed_frontend_origins()
    # Origin do trình duyệt đặt (không spoof được cross-site) là nguồn tin cậy để chọn domain redirect.
    requested = (request.headers.get("origin") or "").strip().rstrip("/")
    if requested and requested in allowed:
        return requested
    return _default_frontend_origin()


def _create_state(via_id: int, frontend_origin: str, review: bool = False) -> str:
    payload = {
        "via_id": via_id,
        "iat": int(time.time()),
        "nonce": secrets.token_urlsafe(16),
        "frontend_origin": frontend_origin,
        "review": review,
    }
    encoded = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(
        settings.facebook_app_secret.encode("utf-8"),
        encoded.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded}.{_b64encode(signature)}"


def _read_state(state: str) -> dict[str, Any]:
    try:
        encoded, supplied_signature = state.split(".", 1)
        expected_signature = hmac.new(
            settings.facebook_app_secret.encode("utf-8"),
            encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(supplied_signature, _b64encode(expected_signature)):
            raise ValueError("Chữ ký không hợp lệ")
        payload = json.loads(_b64decode(encoded))
        issued_at = int(payload["iat"])
        via_id = int(payload["via_id"])
        frontend_origin = str(payload["frontend_origin"]).rstrip("/")
        age = int(time.time()) - issued_at
        if age < -60 or age > _STATE_MAX_AGE_SECONDS:
            raise ValueError("State đã hết hạn")
        if via_id <= 0 or frontend_origin not in _allowed_frontend_origins():
            raise ValueError("Nội dung state không hợp lệ")
        return {"via_id": via_id, "frontend_origin": frontend_origin, "review": payload.get("review") is True}
    except (binascii.Error, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Yêu cầu OAuth không hợp lệ hoặc đã hết hạn.",
        ) from exc


def _callback_redirect(frontend_origin: str, *, success: bool, reason: str = "", review_via: int | None = None) -> RedirectResponse:
    query: dict[str, str] = {"success": "true" if success else "false"}
    if reason:
        query["oauth_error"] = reason
    screen = "adscheck" if review_via else "vias"
    if review_via:
        query.update(review="1", via_id=str(review_via))
    return RedirectResponse(f"{frontend_origin}/{screen}?{urlencode(query)}", status_code=303)


async def _get_meta_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = await client.get(url, params=params, headers=headers)
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Meta trả về phản hồi không hợp lệ") from exc
    if response.is_error or not isinstance(payload, dict) or payload.get("error"):
        logger.error("Meta OAuth bị từ chối: status=%s", response.status_code)
        raise RuntimeError("Meta từ chối yêu cầu OAuth")
    return payload


@router.get("/facebook/login", dependencies=[Depends(require_local_admin_or_owner)])
def facebook_login(
    request: Request,
    via_id: int = Query(..., gt=0),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Tạo URL cấp quyền chính thức, không lấy token từ cookie hoặc DOM."""
    return _authorization_url(request, via_id, db)


@router.get("/facebook/review-login", dependencies=[Depends(require_owner)])
def facebook_review_login(request: Request, via_id: int = Query(gt=0), db: Session = Depends(get_db)) -> dict[str, str]:
    return _authorization_url(request, via_id, db, review=True)


def _authorization_url(request: Request, via_id: int, db: Session, *, review: bool = False) -> dict[str, str]:
    _require_oauth_config()
    if db.get(ViaProfile, via_id) is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy VIA cần cấp quyền.")

    state = _create_state(via_id, _frontend_origin(request), review)
    version = REVIEW_VERSION if review else settings.meta_api_version
    query = urlencode(
        {
            "client_id": settings.facebook_app_id,
            "redirect_uri": settings.facebook_redirect_uri,
            "scope": ",".join(_REVIEW_SCOPES if review else _OAUTH_SCOPES),
            "response_type": "code",
            "state": state,
        }
    )
    return {
        "authorization_url": (
            f"https://www.facebook.com/{version}/dialog/oauth?{query}"
        )
    }


@router.get("/facebook/callback")
async def facebook_callback(
    state: str = Query(..., min_length=1),
    code: str | None = Query(default=None),
    error: str | None = Query(default=None),
    db: Session = Depends(get_db),
    client: httpx.AsyncClient = Depends(get_oauth_http_client),
) -> RedirectResponse:
    """Đổi authorization code lấy long-lived token và lưu ở dạng mã hóa."""
    _require_oauth_config()
    context = _read_state(state)
    frontend_origin = context["frontend_origin"]
    review = context["review"]
    version = REVIEW_VERSION if review else settings.meta_api_version

    def redirect(success: bool, reason: str = "") -> RedirectResponse:
        return _callback_redirect(frontend_origin, success=success, reason=reason,
                                  review_via=context["via_id"] if review else None)

    if error:
        reason = "access_denied" if error == "access_denied" else "meta_error"
        return redirect(False, reason)
    if not code:
        return redirect(False, "missing_code")

    via = db.get(ViaProfile, context["via_id"])
    if via is None:
        return redirect(False, "via_not_found")

    token_url = f"https://graph.facebook.com/{version}/oauth/access_token"
    try:
        short_lived = await _get_meta_json(
            client,
            token_url,
            params={
                "client_id": settings.facebook_app_id,
                "client_secret": settings.facebook_app_secret,
                "redirect_uri": settings.facebook_redirect_uri,
                "code": code,
            },
        )
        short_token = str(short_lived.get("access_token") or "").strip()
        if not short_token:
            raise RuntimeError("Meta không trả về access token ngắn hạn")

        long_lived = await _get_meta_json(
            client,
            token_url,
            params={
                "grant_type": "fb_exchange_token",
                "client_id": settings.facebook_app_id,
                "client_secret": settings.facebook_app_secret,
                "fb_exchange_token": short_token,
            },
        )
        long_token = str(long_lived.get("access_token") or "").strip()
        if not long_token:
            raise RuntimeError("Meta không trả về access token dài hạn")

        identity = await _get_meta_json(
            client,
            f"https://graph.facebook.com/{version}/me",
            params=with_appsecret_proof({"fields": "id,name"}, long_token),
            headers={"Authorization": f"Bearer {long_token}"},
        )
        # /me (Graph v2.0+) trả app-scoped user ID, KHÔNG phải UID thật của VIA, nên không so
        # với via.uid được. Lần đầu: liên kết ID này vào VIA; các lần sau phải trùng ID đã liên kết.
        meta_user_id = str(identity.get("id") or "").strip()
        if not meta_user_id:
            raise RuntimeError("Meta không trả về id người dùng")
        if via.meta_app_user_id and via.meta_app_user_id != meta_user_id:
            return redirect(False, "uid_mismatch")
        linked_elsewhere = db.scalar(
            select(ViaProfile.id).where(
                ViaProfile.meta_app_user_id == meta_user_id, ViaProfile.id != via.id
            )
        )
        if linked_elsewhere is not None:
            return redirect(False, "account_linked_elsewhere")

        via.meta_app_user_id = meta_user_id
        meta_user_name = str(identity.get("name") or "").strip()
        if meta_user_name:
            via.meta_user_name = meta_user_name[:255]

        refreshed_at = utcnow()
        try:
            expires_in = int(long_lived.get("expires_in") or 0)
        except (TypeError, ValueError):
            expires_in = 0
        expires_at = refreshed_at + timedelta(seconds=expires_in) if expires_in > 0 else None
        if review:
            save_review_token(db, via.id, long_token, expires_at)
        else:
            via.access_token = long_token
            via.token_status = "ACTIVE"
            via.last_token_refresh = refreshed_at
            via.token_expires_at = expires_at
            from app.services.meta_access_tier import save_oauth_token
            save_oauth_token(db, via.id, long_token, expires_at)
        db.commit()
    except (httpx.HTTPError, RuntimeError):
        db.rollback()
        return redirect(False, "token_exchange_failed")
    except Exception:
        db.rollback()
        return redirect(False, "secure_storage_failed")

    return redirect(True)
