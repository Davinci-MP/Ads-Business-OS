"""Hồi quy: mặc định từ chối, Client Key phải khớp DB, Origin/header không phải là xác thực."""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.core.access import PUBLIC_ROUTES
from app.core.config import settings
from app.db import get_db
from app.main import app
from app.models.extension_remote import ExtensionClientKey

REMOTE = ("203.0.113.5", 5555)
LOOPBACK = ("127.0.0.1", 5555)
VALID_KEY = "ADSOS-CLI-REGRESSION"
SPOOFS = [
    {},
    {"X-AdsOS-Client-Key": "x"},
    {"X-AdsOS-Client-Key": "khong-ascii-é".encode("latin-1")},
    {"Origin": "chrome-extension://abc"},
    {"Origin": "http://localhost:3000"},
]


@pytest.fixture()
def strict(db, monkeypatch):
    monkeypatch.setattr(settings, "local_admin_bypass", False)
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "staff_auth_secret", "regression-secret")
    key = ExtensionClientKey(client_name="regression", api_key=VALID_KEY, is_active=True, is_internal=True)
    db.add(key)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app, client=REMOTE)
    finally:
        app.dependency_overrides.clear()
        db.rollback()
        db.query(ExtensionClientKey).filter(ExtensionClientKey.api_key.in_([VALID_KEY, "MINE"])).delete(
            synchronize_session=False
        )
        db.commit()


@pytest.mark.parametrize("headers", SPOOFS)
@pytest.mark.parametrize("method,path", [
    ("GET", "/api/v1/vias/extension-client-keys"),
    ("POST", "/api/v1/vias/extension-client-keys"),
    ("DELETE", "/api/v1/vias/extension-client-keys/1"),
    ("GET", "/api/v1/remote-commands"),
    ("GET", "/api/v1/remote-commands/pending"),
    ("POST", "/api/v1/vias/extension-ingest"),
    ("GET", "/api/v1/vias/campaign-drafts"),
    ("GET", "/api/v1/vias/customer-spend-summary"),
    ("POST", "/api/v1/vias/1/sync-browser-cookie"),
    ("GET", "/api/v1/vias/extension-tasks/poll"),
    ("GET", "/api/v1/sheets/sources"),
    ("POST", "/api/v1/sheets/sources"),
    ("GET", "/api/v1/sheets/sources/link-review"),
    ("POST", "/api/v1/sheets/sources/1/sync"),
    ("POST", "/api/v1/sheets/sources/writeback-from-vias"),
    ("GET", "/api/v1/meta-sync/campaigns"),
    ("POST", "/api/v1/meta-sync/run"),
    ("GET", "/api/share/list"),
    ("GET", "/api/share/pending"),
])
def test_external_spoofed_requests_are_rejected(strict, method, path, headers):
    response = strict.request(method, path, headers=headers, json={"client_name": "attacker", "api_key": "MINE"})
    assert response.status_code in (401, 403), response.text


@pytest.mark.parametrize("path", [
    "/api/v1/vias/campaign-drafts",
    "/api/v1/vias/customer-spend-summary",
    "/api/v1/remote-commands",
    "/api/v1/remote-commands/pending",
    "/api/v1/vias/remote-commands/pending",
    "/api/v1/vias/extension-tasks/poll",
    "/api/share/list",
])
def test_valid_db_client_key_still_works(strict, path):
    response = strict.get(path, headers={"X-AdsOS-Client-Key": VALID_KEY})
    assert response.status_code == 200, response.text


def test_valid_client_key_is_not_admin(strict, db):
    headers = {"X-AdsOS-Client-Key": VALID_KEY}
    for method, path in [
        ("GET", "/api/v1/vias/extension-client-keys"),
        ("POST", "/api/v1/vias/extension-client-keys"),
        ("GET", "/api/v1/vias"),
        ("GET", "/api/v1/sheets/sources"),
        ("GET", "/api/v1/meta-sync/campaigns"),
        ("POST", "/api/v1/remote-commands/abc/cancel"),
    ]:
        response = strict.request(method, path, headers=headers, json={"client_name": "attacker"})
        assert response.status_code in (401, 403), f"{method} {path}: {response.status_code}"
    db.query(ExtensionClientKey).filter_by(api_key=VALID_KEY).update({"is_active": False})
    db.commit()
    assert strict.get("/api/v1/remote-commands", headers=headers).status_code in (401, 403)


def _api_routes(routes, prefix=""):
    for route in routes:
        if isinstance(route, APIRoute):
            yield prefix + route.path, route.methods
        elif hasattr(route, "original_router"):
            yield from _api_routes(route.original_router.routes, prefix + route.include_context.prefix)


def test_every_non_public_route_rejects_anonymous_requests(strict):
    """Router mới quên gắn guard vẫn bị chặn; route public mới phải được khai trong access.py."""
    seen, leaked = 0, []
    for template, methods in _api_routes(app.router.routes):
        path = re.sub(r"\{[^}]+\}", "1", template)
        for method in methods:
            if any(method in allowed and pattern.fullmatch(path) for allowed, pattern in PUBLIC_ROUTES):
                continue
            seen += 1
            status = strict.request(method, path).status_code
            # 422: thân request bị validate trước guard trong thân hàm; 404/503: ví chưa mở/chưa cấu hình.
            allowed_codes = {401, 403}
            if path.startswith("/api/v1/exchange/"):
                allowed_codes |= {404, 422, 503}
            if path.startswith(("/api/share", "/api/ai/", "/api/zalo/")):
                allowed_codes |= {422}
            if status not in allowed_codes:
                leaked.append(f"{method} {path} -> {status}")
    assert seen > 300
    assert not leaked, leaked


def test_local_bypass_is_opt_in_local_only_and_unproxied(db, monkeypatch):
    monkeypatch.setattr(settings, "staff_auth_secret", "regression-secret")
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app, client=LOOPBACK)
        path = "/api/v1/meta-sync/campaigns"
        for enabled, env, headers, expected in [
            (False, "local", {}, 401),
            (True, "production", {}, 401),
            (True, "local", {"X-Forwarded-For": "203.0.113.5"}, 401),
            (True, "local", {"Origin": "chrome-extension://abc"}, 401),
            (True, "local", {}, 200),
        ]:
            monkeypatch.setattr(settings, "local_admin_bypass", enabled)
            monkeypatch.setattr(settings, "app_env", env)
            assert client.get(path, headers=headers).status_code == expected, (enabled, env, headers)
    finally:
        app.dependency_overrides.clear()


def test_signing_key_failure_does_not_mint_random_key_in_production(monkeypatch):
    from fastapi import HTTPException

    from app.core import security

    class Broken:
        def get(self, *_args):
            raise RuntimeError("db down")

    monkeypatch.setattr(settings, "staff_auth_secret", "")
    monkeypatch.setattr(security, "_cached_db_signing_key", None)
    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(HTTPException) as failure:
        security._load_or_create_db_signing_key(Broken())
    assert failure.value.status_code == 503
    monkeypatch.setattr(settings, "app_env", "local")
    first = security._load_or_create_db_signing_key(Broken())
    assert security._load_or_create_db_signing_key(Broken()) == first


def test_command_queue_claim_report_cancel_over_http(strict, db):
    """Luồng Extension thật: claim và báo kết quả bằng khóa DB; hủy chỉ dành cho admin."""
    from app.core.security import create_access_token
    from app.models.extension_remote import RemoteViaCommand
    from app.models.staff import StaffUser

    admin = StaffUser(username="queue-admin", full_name="Queue", password_hash="x", role="OWNER", is_active=True)
    first = RemoteViaCommand(via_uid="990001", act_id="990001", status="PENDING")
    second = RemoteViaCommand(via_uid="990002", act_id="990002", status="PENDING")
    db.add_all([admin, first, second])
    db.commit()
    key = {"X-AdsOS-Client-Key": VALID_KEY}
    try:
        claimed = strict.get("/api/v1/remote-commands/pending", params={"via_uid": "990001"}, headers=key)
        assert claimed.status_code == 200 and claimed.json()["id"] == first.public_id, claimed.text
        done = strict.post(
            f"/api/v1/remote-commands/{first.public_id}/status", headers=key, json={"status": "COMPLETED"}
        )
        assert done.status_code == 200, done.text

        cancel = f"/api/v1/remote-commands/{second.public_id}/cancel"
        assert strict.post(cancel, headers=key).status_code == 401
        bearer = {"Authorization": f"Bearer {create_access_token(admin.id)}"}
        cancelled = strict.post(cancel, headers=bearer)
        assert cancelled.status_code == 200 and cancelled.json()["command"]["status"] == "CANCELLED"
        assert strict.get("/api/v1/vias/extension-client-keys", headers=bearer).status_code == 200
    finally:
        db.rollback()
        for row in (first, second, admin):
            db.delete(row)
        db.commit()
