"""Customer Client Key không được chạm route nội bộ và chỉ thấy dữ liệu của chính khách đó."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db import get_db
from app.main import app
from app.models.customer import Customer
from app.models.extension_remote import ExtensionClientKey

CUSTOMER_KEY = "ADSOS-CLI-CUSTOMER-A"
UNBOUND_KEY = "ADSOS-CLI-UNBOUND"
INTERNAL_KEY = "ADSOS-CLI-INTERNAL"
INTERNAL_ROUTES = [
    ("GET", "/api/v1/remote-commands"),
    ("GET", "/api/v1/remote-commands/pending"),
    ("POST", "/api/v1/remote-commands/abc/status"),
    ("GET", "/api/v1/vias/remote-commands/pending"),
    ("POST", "/api/v1/vias/remote-commands/1/complete"),
    ("POST", "/api/v1/vias/extension-tasks"),
    ("GET", "/api/v1/vias/extension-tasks/poll"),
    ("POST", "/api/v1/vias/extension-tasks/1/report"),
    ("GET", "/api/v1/vias/campaign-drafts"),
    ("POST", "/api/v1/vias/campaign-drafts"),
    ("POST", "/api/v1/vias/campaign-drafts/capture-from-act"),
    ("POST", "/api/v1/vias/extension-ingest"),
    ("POST", "/api/v1/vias/1/sync-browser-cookie"),
]
SUMMARY = "/api/v1/vias/customer-spend-summary"


def _key(value):
    return {"X-AdsOS-Client-Key": value}


@pytest.fixture()
def setup(db, monkeypatch):
    monkeypatch.setattr(settings, "local_admin_bypass", False)
    monkeypatch.setattr(settings, "app_env", "production")
    a, b = Customer(name="ISOLATION-A", is_active=True), Customer(name="ISOLATION-B", is_active=True)
    db.add_all([a, b])
    db.flush()
    keys = [
        ExtensionClientKey(client_name="a", api_key=CUSTOMER_KEY, client_id=a.id),
        ExtensionClientKey(client_name="unbound", api_key=UNBOUND_KEY),
        ExtensionClientKey(client_name="agency", api_key=INTERNAL_KEY, is_internal=True),
    ]
    db.add_all(keys)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app, client=("203.0.113.5", 5555)), a, b
    finally:
        app.dependency_overrides.clear()
        db.rollback()
        for row in (*keys, a, b):
            db.delete(row)
        db.commit()


@pytest.mark.parametrize("key", [CUSTOMER_KEY, UNBOUND_KEY])
@pytest.mark.parametrize("method,path", INTERNAL_ROUTES)
def test_customer_key_gets_403_on_internal_routes(setup, method, path, key):
    client, _, _ = setup
    response = client.request(method, path, headers=_key(key), json={})
    assert response.status_code == 403, response.text


def test_internal_key_still_reaches_internal_routes(setup):
    client, _, _ = setup
    for path in ("/api/v1/remote-commands", "/api/v1/vias/campaign-drafts", "/api/v1/vias/extension-tasks/poll"):
        assert client.get(path, headers=_key(INTERNAL_KEY)).status_code == 200, path


def test_spend_summary_is_forced_to_the_key_customer(setup):
    client, a, b = setup

    def ids(params, key):
        response = client.get(SUMMARY, params=params, headers=_key(key))
        assert response.status_code == 200, response.text
        return [row["customer_id"] for row in response.json()["customers"]]

    assert ids({}, CUSTOMER_KEY) == [a.id]
    assert ids({"customer_id": a.id}, CUSTOMER_KEY) == [a.id]
    for other in (b.id, 0):
        assert client.get(SUMMARY, params={"customer_id": other}, headers=_key(CUSTOMER_KEY)).status_code == 403
    assert client.get(SUMMARY, headers=_key(UNBOUND_KEY)).status_code == 403
    assert {a.id, b.id} <= set(ids({}, INTERNAL_KEY))


@pytest.mark.parametrize("app_env,expected", [("staging", 404), ("local", 200)])
def test_api_docs_only_exposed_locally(app_env, expected):
    # docs_url được chốt lúc tạo app nên phải import trong process mới.
    script = (
        "from fastapi.testclient import TestClient\nfrom app.main import app\n"
        "c = TestClient(app)\nprint([c.get(p).status_code for p in ('/docs', '/redoc', '/openapi.json')])"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "APP_ENV": app_env},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.stdout.strip().endswith(str([expected] * 3)), result.stdout + result.stderr
