"""Chính sách truy cập mặc định từ chối: mọi route không khai ở đây đều cần phiên nhân sự."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.core.config import settings

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
# "testclient" là peer giả của Starlette TestClient; socket thật không bao giờ mang giá trị này.
_LOOPBACK_PEERS = _LOOPBACK_HOSTS | {"testclient"}
_PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded")


def _compile(*entries: str) -> list[tuple[frozenset[str], re.Pattern[str]]]:
    compiled = []
    for entry in entries:
        methods, pattern = entry.split(" ", 1)
        compiled.append((frozenset(methods.split("|")), re.compile(pattern)))
    return compiled


# Không cần credential. Webhook và OAuth callback tự xác thực chữ ký/secret/state bên trong.
PUBLIC_ROUTES = _compile(
    r"GET /",
    r"GET /health",
    r"POST /api/v1/auth/login",
    r"GET /api/v1/portal/[^/]+",
    r"POST /api/v1/telegram/webhook",
    r"POST /api/v1/webhooks/pingpong",
    r"GET /api/v1/oauth/facebook/callback",
    r"POST /api/v1/ext/verify-key",
    r"GET /api/v1/ext/version",
    r"GET /api/v1/vias/ping",
    r"GET /(metaos|popup|bm-popup\.html|ext-runner)",
    r"GET /api/(ext-shield|tenant-status)",
    # Báo cáo chia sẻ: public_id khó đoán đóng vai trò khóa, tương tự portal token.
    r"GET /api/share/(?!list$|pending$)[^/]+",
)

# Guard của chính route kiểm tra khóa trong DB hoặc secret máy chủ.
SELF_AUTHENTICATED_ROUTES = _compile(
    r"POST /api/v1/vias/bridge-sync",
    r"POST /api/v1/adscheck/(bridge-fallback-scan|bridge-spend-cap|sync-c4-customers|smit-sync)",
    r"GET /api/v1/adscheck/data",
    r"POST /api/v1/adscheck/accounts/[^/]+/spend-cap",
    r"GET|POST|PUT|DELETE /api/v1/exchange/.+",
    r"POST /api/share",
    r"GET /api/share/(list|pending)",
    r"POST /api/share/(heartbeat|snapshot|edit-result)",
    r"POST /api/share/[^/]+/(status|edits)",
    r"POST /api/(ai/seeding|zalo/notify)",
)

# Admin đã đăng nhập HOẶC X-AdsOS-Client-Key nội bộ (is_internal). Khóa khách nhận 403.
INTERNAL_KEY_ROUTES = _compile(
    r"POST /api/v1/vias/extension-ingest",
    r"POST /api/v1/vias/extension-tasks",
    r"GET /api/v1/vias/extension-tasks/poll",
    r"POST /api/v1/vias/extension-tasks/[^/]+/report",
    r"GET|POST /api/v1/vias/campaign-drafts",
    r"POST /api/v1/vias/campaign-drafts/capture-from-act",
    r"GET /api/v1/vias/remote-commands/pending",
    r"POST /api/v1/vias/remote-commands/[^/]+/complete",
    r"POST /api/v1/vias/[^/]+/sync-browser-cookie",
    r"GET /api/v1/remote-commands(/pending)?",
    r"POST /api/v1/remote-commands/[^/]+/status",
)

# Admin hoặc mọi Client Key đang hoạt động. Route tự giới hạn dữ liệu cho khóa khách.
# Quản lý khóa (/vias/extension-client-keys) cố ý không nằm trong cả hai danh sách.
ANY_CLIENT_KEY_ROUTES = _compile(
    r"GET /api/v1/vias/download-extension",
    r"GET /api/v1/vias/customer-spend-summary",
)
CLIENT_KEY_ROUTES = INTERNAL_KEY_ROUTES + ANY_CLIENT_KEY_ROUTES


def route_matches(request: Request, table: list[tuple[frozenset[str], re.Pattern[str]]]) -> bool:
    # scope["path"] là đúng chuỗi router dùng để khớp; request.url.path có thể bị cắt ở "%3F".
    path = request.scope["path"]
    return any(request.method in methods and pattern.fullmatch(path) for methods, pattern in table)


def is_local_bypass(request: Request) -> bool:
    """Bỏ qua đăng nhập trên máy dev. Phải bật tường minh, chỉ APP_ENV=local, không qua proxy."""
    if not settings.local_admin_bypass or settings.app_env != "local":
        return False
    if not request.client or request.client.host not in _LOOPBACK_PEERS:
        return False
    if any(name in request.headers for name in _PROXY_HEADERS):
        return False
    origin = request.headers.get("origin")
    if not origin:
        return True
    parsed = urlsplit(origin)
    # Helper extension do chrome_launcher sinh ra chỉ được đẩy cookie, không được quyền gì khác.
    if parsed.scheme == "chrome-extension":
        return request.scope["path"].endswith("/sync-browser-cookie")
    return parsed.scheme in {"http", "https"} and parsed.hostname in _LOOPBACK_HOSTS


def verified_client_key(request: Request, db: Session):
    from app.services.metaos_extension import find_active_client_key

    return find_active_client_key(db, request.headers.get("x-adsos-client-key"))


def authorized_client_key(request: Request, db: Session):
    """Khóa hợp lệ cho route Client Key; None nếu không có khóa, 403 nếu khóa khách vào route nội bộ."""
    key = verified_client_key(request, db)
    if key is not None and not key.is_internal and route_matches(request, INTERNAL_KEY_ROUTES):
        raise HTTPException(403, "Client Key khách hàng không được dùng chức năng nội bộ này.")
    return key
