"""Guard quản trị: OWNER/ADMIN đã đăng nhập, Client Key đã xác minh, hoặc bypass dev."""
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.access import (
    CLIENT_KEY_ROUTES,
    PUBLIC_ROUTES,
    is_local_bypass,
    route_matches,
    authorized_client_key,
)
from app.db import get_db

_optional_bearer = HTTPBearer(auto_error=False)


def require_local_admin_or_owner(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: Session = Depends(get_db),
) -> None:
    """Bearer nhân sự luôn được ưu tiên: không phải OWNER/ADMIN thì 403, kể cả trên localhost.

    Client Key chỉ có giá trị trên các route trong CLIENT_KEY_ROUTES.
    """
    if credentials is not None and credentials.scheme.lower() == "bearer":
        from app.core.security import get_current_staff, is_admin_staff  # lazy: tránh import vòng

        user = get_current_staff(credentials, db)
        if not is_admin_staff(user):
            raise HTTPException(403, "Chức năng quản trị chỉ dành cho OWNER hoặc ADMIN.")
        return

    if route_matches(request, PUBLIC_ROUTES):
        return
    if route_matches(request, CLIENT_KEY_ROUTES) and authorized_client_key(request, db) is not None:
        return
    if is_local_bypass(request):
        return
    raise HTTPException(403, "Chức năng quản trị: cần đăng nhập OWNER/ADMIN hoặc Client Key hợp lệ.")


def require_bridge_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: Session = Depends(get_db),
) -> None:
    """Xác thực X-Extension-Key / X-Bridge-Token (hoặc Bearer) dành riêng cho Bridge & /adscheck?ext=1.
    Token này không phải JWT nên không thể truy cập các route quản trị/tài chính khác."""
    from app.api.v1.extension_auth import resolve_extension_access_key

    ext_hdr = (
        request.headers.get("x-extension-key")
        or request.headers.get("X-Extension-Key")
        or request.headers.get("x-bridge-token")
        or request.headers.get("X-Bridge-Token")
    )
    if ext_hdr is not None:
        ctx = resolve_extension_access_key(db, ext_hdr)
        request.state.extension_key_ctx = ctx
        return

    if credentials is not None and credentials.scheme.lower() == "bearer":
        try:
            ctx = resolve_extension_access_key(db, credentials.credentials)
            request.state.extension_key_ctx = ctx
            return
        except HTTPException:
            pass
        from app.core.security import get_current_staff

        try:
            user = get_current_staff(credentials, db)
        except HTTPException:
            user = None
        if user is not None and getattr(user, "role", None) == "OWNER" and getattr(user, "is_active", False):
            request.state.extension_key_ctx = None
            return
        raise HTTPException(401, "Key Extension hoặc phiên đăng nhập không hợp lệ.")

    if is_local_bypass(request):
        request.state.extension_key_ctx = None
        return

    raise HTTPException(401, "Thiếu X-Extension-Key hoặc X-Bridge-Token.")


def require_adscheck_read_access(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: Session = Depends(get_db),
) -> None:
    """Cho phép Admin (local/OWNER JWT) hoặc người giữ X-Extension-Key hợp lệ đọc dữ liệu /adscheck."""
    ext_hdr = (
        request.headers.get("x-extension-key")
        or request.headers.get("X-Extension-Key")
        or request.headers.get("x-bridge-token")
        or request.headers.get("X-Bridge-Token")
    )
    if ext_hdr is not None:
        from app.api.v1.extension_auth import resolve_extension_access_key

        ctx = resolve_extension_access_key(db, ext_hdr)
        request.state.extension_key_ctx = ctx
        return

    request.state.extension_key_ctx = None
    require_local_admin_or_owner(request, credentials, db)
