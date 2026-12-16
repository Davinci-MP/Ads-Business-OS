"""D-110: GET /adscheck/smit-bridge-extension/download."""
import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core import extension_bundle as eb
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.main import app
from app.models.staff import StaffUser

URL = "/api/v1/adscheck/smit-bridge-extension/download"
REPO_SRC = Path(__file__).resolve().parents[3] / "extensions" / "smit-crm-bridge"


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "dl-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "smit_bridge_token", "SECRET-SMIT-TOKEN")
    admin = StaffUser(username="d-admin", role="ADMIN", password_hash="x", is_active=True)
    staff = StaffUser(username="d-staff", role="STAFF_OPS", password_hash="x", is_active=True, permissions=["can_send_telegram"])
    db.add_all([admin, staff]); db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield type("C", (), dict(admin=admin, staff=staff, client=TestClient(app)))
    app.dependency_overrides.pop(get_db, None)


def bearer(u):
    return {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"}


def test_auth_401_403_200(ctx):
    assert ctx.client.get(URL).status_code == 401
    assert ctx.client.get(URL, headers={"X-Bridge-Token": "SECRET-SMIT-TOKEN"}).status_code in (401, 403)
    assert ctx.client.get(URL, headers=bearer(ctx.staff)).status_code == 403
    r = ctx.client.get(URL, headers=bearer(ctx.admin))
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    version = json.loads((REPO_SRC / "manifest.json").read_text(encoding="utf-8"))["version"]
    assert r.headers["content-disposition"] == f'attachment; filename="smit-crm-bridge-v{version}.zip"'


def test_zip_content_layout_and_exclusions(ctx):
    r = ctx.client.get(URL, headers=bearer(ctx.admin))
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = z.namelist()
        assert z.testzip() is None
        for f in ("manifest.json", "content.js", "background.js", "popup.html", "popup.js", "parse.js", "autosync.js", "README.md"):
            assert f"smit-crm-bridge/{f}" in names, f
        assert all(n.startswith("smit-crm-bridge/") for n in names)
        assert not [n for n in names if n.endswith(".test.mjs") or "/tests/" in n or "node_modules" in n or n.endswith(".DS_Store") or "__pycache__" in n]
        assert json.loads(z.read("smit-crm-bridge/manifest.json"))["manifest_version"] == 3
        assert b"SECRET-SMIT-TOKEN" not in b"".join(z.read(n) for n in names)


def test_missing_directory_returns_clear_404(ctx, monkeypatch):
    monkeypatch.setattr(eb, "smit_bridge_dir", lambda: None)
    r = ctx.client.get(URL, headers=bearer(ctx.admin))
    assert r.status_code == 404 and "smit-crm-bridge" in r.json()["detail"]


def test_bad_manifest_returns_500_not_crash(ctx, monkeypatch, tmp_path):
    (tmp_path / "manifest.json").write_text("{không phải json", encoding="utf-8")
    monkeypatch.setattr(eb, "smit_bridge_dir", lambda: tmp_path)
    r = ctx.client.get(URL, headers=bearer(ctx.admin))
    assert r.status_code == 500 and "manifest" in r.json()["detail"]


def test_docker_bundle_matches_source():
    """Image API chỉ có apps/api: bản chép trong app/static phải khớp mã nguồn (chạy `node build-bundle.mjs` nếu lệch)."""
    assert (eb.SMIT_BUNDLE_DIR / "manifest.json").is_file()
    src = {p.relative_to(REPO_SRC).as_posix(): p.read_bytes() for p in eb.smit_bridge_files(REPO_SRC)}
    bundled = {p.relative_to(eb.SMIT_BUNDLE_DIR).as_posix(): p.read_bytes() for p in eb.smit_bridge_files(eb.SMIT_BUNDLE_DIR)}
    assert bundled == src


def test_fallback_to_bundle_when_repo_dir_absent(monkeypatch):
    monkeypatch.setattr(eb, "find_in_repo", lambda *parts: None)
    assert eb.smit_bridge_dir() == eb.SMIT_BUNDLE_DIR
    content, name = eb.build_smit_bridge_zip()
    assert name.startswith("smit-crm-bridge-v") and zipfile.ZipFile(io.BytesIO(content)).namelist()
