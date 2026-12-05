"""Kho cấu hình tích hợp nhập trên web: kiểm tra giá trị, mã hóa, áp dụng, phân quyền, không lộ bí mật."""

import base64
import itertools
import json
import os

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.google_service_account import SERVICE_ACCOUNT_DECRYPT_ERROR
from app.core.security import create_access_token, hash_password
from app.db import get_db
from app.main import app
from app.models.app_setting import AppSetting
from app.models.staff import KNOWN_DEFAULT_ADMIN_PASSWORD, StaffAuditLog, StaffUser, verify_password
from app.services import app_settings as store
from app.services import integration_checks as checks

_seq = itertools.count(1)
APP_SECRET = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
SERVICE_ACCOUNT = {
    "type": "service_account", "project_id": "p", "client_email": "bot@p.iam.gserviceaccount.com",
    "private_key": "-----BEGIN PRIVATE KEY-----\nABC\n-----END PRIVATE KEY-----\n",
}


@pytest.fixture
def db(isolated_db):
    return isolated_db


@pytest.fixture(autouse=True)
def master_key(monkeypatch, db):
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "staff_auth_secret", "app-settings-fixture-signing-key")
    for name in ("ADSOS_GOOGLE_SERVICE_ACCOUNT_FILE", "ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_APPLICATION_CREDENTIALS",
                 "ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID"):
        monkeypatch.delenv(name, raising=False)
    yield
    store.reset_overrides()


def _user(db, role: str) -> StaffUser:
    n = next(_seq)
    user = StaffUser(username=f"cfg_{role.lower()}_{n}", full_name=role,
                     password_hash=hash_password("Secret123!"), role=role, is_active=True)
    db.add(user)
    db.commit()
    return user


# --------------------------------------------------------------------- kiểm tra giá trị
@pytest.mark.parametrize(("key", "raw", "expected"), [
    ("FACEBOOK_APP_ID", ' "1129040860035919" \n', "1129040860035919"),
    ("FACEBOOK_APP_SECRET", f"  {APP_SECRET}\n", APP_SECRET),
    ("FACEBOOK_REDIRECT_URI", "https://api.vextech.vn/api/v1/oauth/facebook/callback",
     "https://api.vextech.vn/api/v1/oauth/facebook/callback"),
    ("FACEBOOK_REDIRECT_URI", "http://localhost:8000/api/v1/oauth/facebook/callback",
     "http://localhost:8000/api/v1/oauth/facebook/callback"),
    ("GOOGLE_SHEETS_SPREADSHEET_ID",
     "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit#gid=0",
     "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"),
    ("TRON_WALLET_ADDRESS", "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE", "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"),
    ("EXCHANGE_ALLOW_REMOTE", "True", "true"),
    ("EXCHANGE_ALLOW_REMOTE", False, "false"),
    ("EXCHANGE_UI_ORIGINS", "https://ads.vextech.vn/, http://localhost:3000",
     "https://ads.vextech.vn,http://localhost:3000"),
])
def test_gia_tri_hop_le_duoc_chuan_hoa(key, raw, expected):
    assert store.SPEC_BY_KEY[key].normalize(raw) == expected


@pytest.mark.parametrize(("key", "raw"), [
    ("FACEBOOK_APP_ID", "abc"), ("FACEBOOK_APP_ID", "123"), ("FACEBOOK_APP_SECRET", "ngan"),
    ("FACEBOOK_APP_SECRET", "co khoang trang " + APP_SECRET),
    ("FACEBOOK_REDIRECT_URI", "http://api.vextech.vn/api/v1/oauth/facebook/callback"),  # HTTP ngoài local
    ("FACEBOOK_REDIRECT_URI", "https://api.vextech.vn/sai-duong-dan"),
    ("FACEBOOK_REDIRECT_URI", "https://api.vextech.vn/api/v1/oauth/facebook/callback?x=1"),
    ("TRON_WALLET_ADDRESS", "0x123"), ("TRON_API_KEY", "x"), ("GEMINI_API_KEY", "ngan"),
    ("EXCHANGE_ALLOW_REMOTE", "co"), ("EXCHANGE_UI_ORIGINS", "ads.vextech.vn"), ("EXCHANGE_UI_ORIGINS", " , "),
    ("GOOGLE_SERVICE_ACCOUNT_JSON", "khong phai json"),
    ("GOOGLE_SERVICE_ACCOUNT_JSON", json.dumps({"type": "authorized_user"})),
    ("GOOGLE_SERVICE_ACCOUNT_JSON", json.dumps({**SERVICE_ACCOUNT, "private_key": "x"})),
    ("GOOGLE_SHEETS_SPREADSHEET_ID", "!!"),
])
def test_gia_tri_sai_bi_tu_choi(key, raw):
    with pytest.raises(ValueError):
        store.SPEC_BY_KEY[key].normalize(raw)


def test_service_account_json_chap_nhan_xuong_dong_that_trong_private_key():
    pasted = json.dumps(SERVICE_ACCOUNT).replace("\\n", "\n")  # như khi dán file có xuống dòng thật
    normalized = store.SPEC_BY_KEY["GOOGLE_SERVICE_ACCOUNT_JSON"].normalize(pasted)
    assert json.loads(normalized)["private_key"].startswith("-----BEGIN PRIVATE KEY-----\nABC")


def test_service_account_base64_luu_ma_hoa_va_bao_loi_khi_doi_master_key(db, monkeypatch):
    key = store.GOOGLE_SERVICE_ACCOUNT_KEY
    encoded = base64.b64encode(json.dumps(SERVICE_ACCOUNT).encode()).decode()
    assert store.save_values(db, {key: encoded}, actor="fixture") == [key]
    row = db.get(AppSetting, key)
    assert "PRIVATE KEY" not in row.encrypted_value
    assert json.loads(os.environ["ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON"]) == SERVICE_ACCOUNT

    store.reset_overrides()
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())
    assert key in store.load_overrides(db)["failed"]
    result = checks.run_check("google_sheets", db)
    assert not result["ok"] and result["message"] == SERVICE_ACCOUNT_DECRYPT_ERROR
    assert row.encrypted_value not in str(result)


def test_khoa_ngoai_whitelist_bi_tu_choi_va_co_ghi_that_khong_nam_trong_form():
    with pytest.raises(store.AppSettingsValidationError) as exc:
        store.validate_values({"ADSOS_META_WRITES_ENABLED": "true"})
    assert "ADSOS_META_WRITES_ENABLED" in exc.value.errors
    assert not {"META_WRITES_ENABLED", "CUSTOMER_SHEETS_WRITES_ENABLED"} & set(store.SPEC_BY_KEY)


# --------------------------------------------------------------------- lưu / áp dụng / xóa
def test_luu_ma_hoa_ap_dung_va_xoa_khoi_phuc_gia_tri_goc(db, monkeypatch):
    monkeypatch.setattr(settings, "facebook_app_secret", "gia-tri-env-goc-0123456789")
    store.save_values(db, {"FACEBOOK_APP_ID": "1129040860035919", "FACEBOOK_APP_SECRET": APP_SECRET}, actor="owner")
    db.commit()
    assert settings.facebook_app_id == "1129040860035919"
    assert settings.facebook_app_secret == APP_SECRET

    row = db.get(AppSetting, "FACEBOOK_APP_SECRET")
    assert APP_SECRET not in row.encrypted_value and row.updated_by == "owner"  # mã hóa, có người sửa

    assert store.clear_value(db, "FACEBOOK_APP_SECRET") is True
    db.commit()
    assert settings.facebook_app_secret == "gia-tri-env-goc-0123456789"  # về giá trị env ban đầu
    assert store.clear_value(db, "FACEBOOK_APP_SECRET") is False


def test_khoa_dich_env_ghi_vao_os_environ_va_xoa_thi_go_bo(db):
    store.save_values(db, {"GOOGLE_SHEETS_SPREADSHEET_ID": "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"}, actor="o")
    db.commit()
    assert os.environ["ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID"] == "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    store.clear_value(db, "GOOGLE_SHEETS_SPREADSHEET_ID")
    db.commit()
    assert "ADSOS_GOOGLE_SHEETS_SPREADSHEET_ID" not in os.environ


def test_bool_ap_dung_dung_kieu(db):
    store.save_values(db, {"EXCHANGE_ALLOW_REMOTE": True}, actor="o")
    db.commit()
    assert settings.exchange_allow_remote is True
    store.save_values(db, {"EXCHANGE_ALLOW_REMOTE": "false"}, actor="o")
    db.commit()
    assert settings.exchange_allow_remote is False


def test_luu_nguyen_tu_mot_khoa_sai_thi_khong_luu_khoa_nao(db):
    with pytest.raises(store.AppSettingsValidationError) as exc:
        store.save_values(db, {"FACEBOOK_APP_ID": "1129040860035919", "TRON_WALLET_ADDRESS": "sai"}, actor="o")
    assert set(exc.value.errors) == {"TRON_WALLET_ADDRESS"}
    assert db.get(AppSetting, "FACEBOOK_APP_ID") is None


def test_chua_co_master_key_thi_tu_choi_luu_voi_thong_bao_ro(db, monkeypatch):
    monkeypatch.setattr(settings, "exchange_master_key", "")
    with pytest.raises(store.AppSettingsError) as exc:
        store.save_values(db, {"FACEBOOK_APP_ID": "1129040860035919"}, actor="o")
    assert exc.value.status_code == 503 and "ADSOS_EXCHANGE_MASTER_KEY" in str(exc.value)
    assert db.get(AppSetting, "FACEBOOK_APP_ID") is None


def test_khoi_dong_lai_nap_lai_tu_db(db):
    store.save_values(db, {"FACEBOOK_APP_ID": "1129040860035919"}, actor="o")
    db.commit()
    store.reset_overrides()  # giả lập tiến trình mới: chưa có override
    assert settings.facebook_app_id != "1129040860035919"
    assert store.load_overrides(db)["applied"] == ["FACEBOOK_APP_ID"]
    assert settings.facebook_app_id == "1129040860035919"


def test_doi_master_key_thi_bao_loi_giai_ma_va_khong_ap_gia_tri_hong(db, monkeypatch):
    store.save_values(db, {"TRON_API_KEY": "11111111-2222-3333-4444-555555555555"}, actor="o")
    db.commit()
    store.reset_overrides()
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())  # khóa khác
    assert store.load_overrides(db) == {"applied": [], "failed": ["TRON_API_KEY"]}
    item = next(i for g in store.describe_groups(db) for i in g["items"] if i["key"] == "TRON_API_KEY")
    assert item["source"] == "db_error" and not item["configured"]


def test_mo_ta_khong_bao_gio_chua_bi_mat(db):
    store.save_values(db, {
        "FACEBOOK_APP_SECRET": APP_SECRET, "GEMINI_API_KEY": "AIzaSyDUMMYDUMMYDUMMYDUMMY1234",
        "GOOGLE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT), "FACEBOOK_APP_ID": "1129040860035919",
    }, actor="o")
    db.commit()
    dump = json.dumps(store.describe_groups(db), ensure_ascii=False)
    for secret in (APP_SECRET, "AIzaSyDUMMYDUMMYDUMMYDUMMY1234", "PRIVATE KEY", "ABC\\n"):
        assert secret not in dump
    items = {i["key"]: i for g in store.describe_groups(db) for i in g["items"]}
    assert items["FACEBOOK_APP_SECRET"]["hint"] == "••••" + APP_SECRET[-4:]
    assert items["GOOGLE_SERVICE_ACCOUNT_JSON"]["hint"] == "bot@p.iam.gserviceaccount.com"
    assert items["FACEBOOK_APP_ID"]["value"] == "1129040860035919"  # không bí mật nên hiện để kiểm tra


# --------------------------------------------------------------------- API + phân quyền
@pytest.fixture()
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def _auth(user: StaffUser) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


def test_api_chi_owner_duoc_truy_cap(db, client):
    assert client.get("/api/v1/settings/integrations").status_code in (401, 403)
    staff = _user(db, "STAFF_SUPPORT")
    assert client.get("/api/v1/settings/integrations", headers=_auth(staff)).status_code == 403
    assert client.put("/api/v1/settings/integrations", headers=_auth(staff),
                      json={"values": {"FACEBOOK_APP_ID": "1129040860035919"}}).status_code == 403
    assert client.post("/api/v1/settings/integrations/test/facebook", headers=_auth(staff)).status_code == 403
    assert db.get(AppSetting, "FACEBOOK_APP_ID") is None


def test_api_owner_luu_va_doc_khong_lo_bi_mat(db, client):
    owner = _user(db, "OWNER")
    res = client.put("/api/v1/settings/integrations", headers=_auth(owner),
                     json={"values": {"FACEBOOK_APP_ID": "1129040860035919", "FACEBOOK_APP_SECRET": APP_SECRET}})
    assert res.status_code == 200, res.text
    assert res.headers["cache-control"] == "no-store"
    assert res.json()["saved"] == ["FACEBOOK_APP_ID", "FACEBOOK_APP_SECRET"]
    assert APP_SECRET not in res.text
    assert APP_SECRET not in client.get("/api/v1/settings/integrations", headers=_auth(owner)).text

    audit = db.scalars(select(StaffAuditLog).where(StaffAuditLog.staff_id == owner.id)).all()
    assert any(a.action_type == "UPDATE_INTEGRATION_SETTING" and APP_SECRET not in (a.detail or "") for a in audit)


def test_api_gia_tri_sai_tra_422_kem_loi_theo_khoa(db, client):
    owner = _user(db, "OWNER")
    res = client.put("/api/v1/settings/integrations", headers=_auth(owner),
                     json={"values": {"FACEBOOK_APP_ID": "abc", "EXCHANGE_UI_ORIGINS": "https://ads.vextech.vn"}})
    assert res.status_code == 422
    assert set(res.json()["detail"]["errors"]) == {"FACEBOOK_APP_ID"}
    assert db.get(AppSetting, "EXCHANGE_UI_ORIGINS") is None  # không lưu dở


def test_api_xoa_va_khoa_la_tra_404(db, client):
    owner = _user(db, "OWNER")
    client.put("/api/v1/settings/integrations", headers=_auth(owner), json={"values": {"FACEBOOK_APP_ID": "1129040860035919"}})
    ok = client.delete("/api/v1/settings/integrations/FACEBOOK_APP_ID", headers=_auth(owner))
    assert ok.status_code == 200 and ok.json()["removed"] is True
    assert client.delete("/api/v1/settings/integrations/ADSOS_META_WRITES_ENABLED", headers=_auth(owner)).status_code == 404


def test_api_nhom_khong_co_kiem_tra_tra_404(db, client):
    owner = _user(db, "OWNER")
    assert client.post("/api/v1/settings/integrations/test/exchange", headers=_auth(owner)).status_code == 404


def test_api_thieu_master_key_tra_503_chi_dan_ro(db, client, monkeypatch):
    owner = _user(db, "OWNER")
    monkeypatch.setattr(settings, "exchange_master_key", "")
    res = client.put("/api/v1/settings/integrations", headers=_auth(owner), json={"values": {"FACEBOOK_APP_ID": "1129040860035919"}})
    assert res.status_code == 503 and "ADSOS_EXCHANGE_MASTER_KEY" in res.json()["detail"]


# --------------------------------------------------------------------- kiểm tra kết nối
def test_check_facebook(monkeypatch):
    monkeypatch.setattr(settings, "facebook_app_id", "1129040860035919")
    monkeypatch.setattr(settings, "facebook_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "facebook_redirect_uri", "https://api.vextech.vn/api/v1/oauth/facebook/callback")
    seen = []

    def ok(request):
        seen.append(request)
        return httpx.Response(200, json={"access_token": "1129040860035919|abc"})

    result = checks.check_facebook(httpx.MockTransport(ok))
    assert result["ok"] and seen[0].url.params["grant_type"] == "client_credentials"

    def bad(request):
        return httpx.Response(400, json={"error": {"message": "Error validating client secret."}})

    failed = checks.check_facebook(httpx.MockTransport(bad))
    assert not failed["ok"] and "Error validating client secret" in failed["message"] and APP_SECRET not in failed["message"]

    monkeypatch.setattr(settings, "facebook_app_secret", "")
    assert "App Secret" in checks.check_facebook()["message"]


def test_check_ai(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    assert not checks.check_ai()["ok"]
    monkeypatch.setattr(settings, "gemini_api_key", "AIzaSyDUMMYDUMMYDUMMYDUMMY1234")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"models": []})

    assert checks.check_ai(httpx.MockTransport(handler))["ok"]
    assert "key" not in seen[0].url.params  # khóa đi bằng header, không nằm trên URL
    forbidden = checks.check_ai(httpx.MockTransport(lambda r: httpx.Response(403, json={})))
    assert not forbidden["ok"]


def test_check_tron(monkeypatch):
    class NoWallet:
        def scalar(self, *args, **kwargs):
            return None

    monkeypatch.setattr(settings, "tron_wallet_address", "")
    assert "địa chỉ ví" in checks.check_tron(NoWallet())["message"]
    monkeypatch.setattr(settings, "tron_wallet_address", "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE")
    down = checks.check_tron(NoWallet(), httpx.MockTransport(lambda r: httpx.Response(500, json={})))
    assert not down["ok"] and "500" in down["message"]


def test_check_google_sheets(monkeypatch):
    import app.connectors.sheets as sheets_module

    class Fake:
        mode = "live"

        def __init__(self, result):
            self._result = result

        def list_sheets(self):
            if isinstance(self._result, Exception):
                raise self._result
            return self._result

    monkeypatch.setenv("ADSOS_GOOGLE_SERVICE_ACCOUNT_JSON", json.dumps(SERVICE_ACCOUNT))
    monkeypatch.setattr(sheets_module, "GoogleSheetsConnector", lambda: Fake([{"title": "A"}, {"title": "B"}]))
    good = checks.check_google_sheets()
    assert good["ok"] and good["details"]["tab_count"] == 2
    assert good["details"]["service_account_email"] == "bot@p.iam.gserviceaccount.com"

    monkeypatch.setattr(sheets_module, "GoogleSheetsConnector", lambda: Fake(RuntimeError("HTTP 403 không có quyền")))
    denied = checks.check_google_sheets()
    assert not denied["ok"] and "bot@p.iam.gserviceaccount.com" in denied["message"]  # chỉ rõ email cần chia sẻ

    class Mock:
        mode = "mock"

    monkeypatch.setattr(sheets_module, "GoogleSheetsConnector", lambda: Mock())
    assert "Chưa đủ cấu hình" in checks.check_google_sheets()["message"]


# --------------------------------------------------------------------- biến nền
def test_bootstrap_canh_bao_admin_dung_mat_khau_mac_dinh(db):
    admin = db.scalar(select(StaffUser).where(StaffUser.username == "admin"))
    created = admin is None
    if created:
        admin = StaffUser(username="admin", full_name="Admin", role="OWNER", is_active=True,
                          password_hash=hash_password(KNOWN_DEFAULT_ADMIN_PASSWORD))
        db.add(admin)
    original_hash = admin.password_hash
    try:
        admin.password_hash = hash_password(KNOWN_DEFAULT_ADMIN_PASSWORD)
        db.commit()
        weak = next(i for i in checks.bootstrap_status(db) if i["id"] == "admin_password")
        assert weak["ok"] is False

        admin.password_hash = hash_password("Mat-khau-manh-moi-2026!")
        db.commit()
        strong = next(i for i in checks.bootstrap_status(db) if i["id"] == "admin_password")
        assert strong["ok"] is True
    finally:
        if created:
            db.delete(admin)
        else:
            admin.password_hash = original_hash
        db.commit()


def test_bootstrap_hien_co_ghi_that_chi_doc_va_khong_tra_gia_tri_nhay_cam(db):
    items = {i["id"]: i for i in checks.bootstrap_status(db)}
    assert items["meta_writes"]["readonly"] and items["sheets_writes"]["readonly"]
    assert items["master_key"]["ok"] is True
    dump = json.dumps(items, ensure_ascii=False)
    assert settings.exchange_master_key not in dump


def test_bootstrap_checks_signing_secret_in_the_supplied_db(db, monkeypatch):
    monkeypatch.setattr(settings, "staff_auth_secret", "")
    assert not next(i for i in checks.bootstrap_status(db) if i["id"] == "staff_secret")["ok"]
    db.add(AppSetting(key="staff_auth_signing_secret", encrypted_value="fixture-ciphertext"))
    db.commit()
    items = checks.bootstrap_status(db)
    assert next(i for i in items if i["id"] == "staff_secret")["ok"]
    assert "fixture-ciphertext" not in json.dumps(items)


# --------------------------------------------------------------------- đổi mật khẩu (form trên web)
def test_doi_mat_khau_chan_trung_cu_va_mat_khau_mac_dinh(db, client):
    owner = _user(db, "OWNER")  # mật khẩu hiện tại: Secret123!
    url = "/api/v1/auth/change-password"
    wrong = client.post(url, headers=_auth(owner), json={"old_password": "sai-mat-khau", "new_password": "Mat-khau-moi-2026!"})
    assert wrong.status_code == 400 and "không đúng" in wrong.json()["detail"]
    same = client.post(url, headers=_auth(owner), json={"old_password": "Secret123!", "new_password": "Secret123!"})
    assert same.status_code == 400 and "khác" in same.json()["detail"]
    default = client.post(url, headers=_auth(owner), json={"old_password": "Secret123!", "new_password": KNOWN_DEFAULT_ADMIN_PASSWORD})
    assert default.status_code == 400 and "mặc định" in default.json()["detail"]
    db.refresh(owner)
    assert verify_password(owner.password_hash, "Secret123!")  # chưa đổi gì

    ok = client.post(url, headers=_auth(owner), json={"old_password": "Secret123!", "new_password": "Mat-khau-moi-2026!"})
    assert ok.status_code == 200
    db.refresh(owner)
    assert verify_password(owner.password_hash, "Mat-khau-moi-2026!")
