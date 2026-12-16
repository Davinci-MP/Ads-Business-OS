"""D-108: POST /adscheck/smit-sync (SMIT Ads Check V6 -> synced_ad_accounts)."""
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.main import app
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.staff import StaffUser
from app.models.via import SyncedAdAccount, ViaProfile
from app.services import smit_sync as svc

TOKEN = "smit-fixture-token-123"


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "smit_bridge_token", TOKEN)
    monkeypatch.setattr(settings, "staff_auth_secret", "smit-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "production")  # không dựa vào local bypass
    admin = StaffUser(username="s-admin", role="ADMIN", password_hash="x", is_active=True)
    staff = StaffUser(username="s-staff", role="STAFF_OPS", password_hash="x", is_active=True, permissions=["can_send_telegram"])
    customer = Customer(name="Khách giữ nguyên")
    via = ViaProfile(uid="670000000777", profile_name="v", profile_dir="p/v", user_agent="UA", encrypted_credentials="x")
    db.add_all([admin, staff, customer, via]); db.flush()
    acc = SyncedAdAccount(via_profile_id=via.id, customer_id=customer.id, act_id="123456789012345", name="TK CRM", status_dot="DIE",
                          account_status=2, balance=1.0, total_spend=2.0, spend_cap=3.0, currency="USD", service_fee_rate=Decimal("0.07"),
                          holder_via_ids_json="[1]")
    db.add(acc); db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield type("C", (), dict(db=db, acc=acc, customer=customer, via=via, admin=admin, staff=staff, client=TestClient(app)))
    app.dependency_overrides.pop(get_db, None)


def bearer(user):
    return {"Authorization": f"Bearer {create_access_token(user.id, token_version=user.token_version)}"}


URL = "/api/v1/adscheck/smit-sync"
ROW = {"account": "Tài khoản demo\n123456789012345", "status_text": "Đang hoạt động", "balance": "1.250.000 ₫",
       "spend": "9.876.543,5", "spend_cap": "Không giới hạn", "threshold": "500.000", "daily_limit": "$1,500.50",
       "currency": "vnd", "disable_reason": "-"}


def test_auth_token_admin_and_denials(ctx):
    c = ctx.client
    assert c.post(URL, json={"accounts": [ROW]}).status_code == 401
    assert c.post(URL, json={"accounts": [ROW]}, headers={"X-Bridge-Token": "sai"}).status_code == 401
    assert c.post(URL, json={"accounts": [ROW]}, headers=bearer(ctx.staff)).status_code == 403
    assert c.post(URL, json={"accounts": [ROW]}, headers={"X-Bridge-Token": TOKEN}).status_code == 200
    assert c.post(URL, json={"accounts": [ROW]}, headers=bearer(ctx.admin)).status_code == 200


def test_token_disabled_when_env_empty(ctx, monkeypatch):
    monkeypatch.setattr(settings, "smit_bridge_token", "")
    assert ctx.client.post(URL, json={"accounts": [ROW]}, headers={"X-Bridge-Token": ""}).status_code == 401
    assert ctx.client.post(URL, json={"accounts": [ROW]}, headers={"X-Bridge-Token": "x"}).status_code == 401


def test_extension_key_of_customer_is_not_enough(ctx):
    from app.models.extension_auth import ExtensionAccessKey
    ctx.db.add(ExtensionAccessKey(key_value="adsos_ext_cust", label="k", customer_id=ctx.customer.id, is_active=True)); ctx.db.commit()
    assert ctx.client.post(URL, json={"accounts": [ROW]}, headers={"X-Extension-Key": "adsos_ext_cust"}).status_code == 401
    assert ctx.client.post(URL, json={"accounts": [ROW]}, headers={"X-Bridge-Token": "adsos_ext_cust"}).status_code == 401


def test_upsert_updates_metrics_keeps_customer_and_fee(ctx):
    r = ctx.client.post(URL, json={"accounts": [ROW]}, headers={"X-Bridge-Token": TOKEN})
    body = r.json()
    assert (body["total"], body["updated"], body["created"], body["skipped"], body["errors"]) == (1, 1, 0, 0, 0)
    ctx.db.expire_all()
    a = ctx.db.get(SyncedAdAccount, ctx.acc.id)
    assert (a.status_dot, a.account_status, a.currency) == ("LIVE", 1, "VND")
    assert (a.balance, a.total_spend, a.amount_spent, a.spend_cap, a.threshold, a.ad_trust_dsl) == (
        1250000.0, 9876543.5, 9876543.5, 0.0, 500000.0, 1500.5)
    assert a.customer_id == ctx.customer.id and a.via_profile_id == ctx.via.id
    assert a.service_fee_rate == Decimal("0.0700") and a.holder_via_ids_json == "[1]" and a.name == "TK CRM"
    audit = ctx.db.query(AuditLog).filter_by(action="SMIT_SYNC").one()
    assert audit.actor == "smit-bridge" and TOKEN not in str(audit.detail)


def test_unknown_account_skipped_and_missing_fields_keep_old_values(ctx):
    rows = [{"account_id": "act_999999999999999", "status_text": "Hoạt động"}, {"account_id": "123456789012345", "status_text": "???"}, {"name": "không id"}]
    body = ctx.client.post(URL, json={"accounts": rows}, headers={"X-Bridge-Token": TOKEN}).json()
    assert (body["total"], body["updated"], body["created"], body["skipped"]) == (3, 0, 0, 2)
    assert {s["reason"] for s in body["skipped_items"]} == {"NOT_IN_CRM", "NO_ACCOUNT_ID"}
    assert body["warnings"][0]["field"] == "status"
    ctx.db.expire_all()
    a = ctx.db.get(SyncedAdAccount, ctx.acc.id)
    assert (a.status_dot, a.balance, a.total_spend, a.spend_cap, a.currency) == ("DIE", 1.0, 2.0, 3.0, "USD")  # không ghi đè bằng 0


def test_csv_fallback_and_duplicates(ctx):
    csv_text = "Tài khoản\tTrạng thái\tSố dư\tTổng tiêu\tTiền tệ\n" \
               "TK A act_123456789012345\tVô hiệu hóa\t100,50\t$2,000.25\tUSD\n" \
               "TK A act_123456789012345\tBị khóa\t200\t300\tUSD\n"
    body = ctx.client.post(URL, json={"csv_text": csv_text}, headers={"X-Bridge-Token": TOKEN}).json()
    assert (body["total"], body["updated"], body["duplicates"]) == (2, 1, 1)  # dòng sau thắng
    ctx.db.expire_all()
    a = ctx.db.get(SyncedAdAccount, ctx.acc.id)
    assert (a.status_dot, a.balance, a.total_spend) == ("DIE", 200.0, 300.0)
    assert ctx.client.post(URL, json={"csv_text": "a,b\n1,2"}, headers={"X-Bridge-Token": TOKEN}).status_code == 422
    assert ctx.client.post(URL, json={"accounts": []}, headers={"X-Bridge-Token": TOKEN}).status_code == 422


@pytest.mark.parametrize("text,expected", [
    ("Đang hoạt động", "LIVE"), ("hoạt động", "LIVE"), ("ACTIVE", "LIVE"), ("LIVE", "LIVE"), ("1", "LIVE"),
    ("Vô hiệu hóa", "DIE"), ("Bị khóa", "DIE"), ("die", "DIE"), ("DISABLED", "DIE"), ("Không hoạt động", "DIE"), ("2", "DIE"),
    ("Nợ thuế", "WARNING"), ("UNSETTLED", "WARNING"), ("Cần xác minh", "WARNING"),
])
def test_status_mapping(text, expected):
    assert svc.map_status(text)[1] == expected


def test_status_unknown_and_empty():
    assert svc.map_status("lạ hoắc") is None and svc.map_status("-") is None and svc.map_status(None) is None


@pytest.mark.parametrize("raw,expected", [
    ("1.234.567 ₫", "1234567.00"), ("$1,234.50", "1234.50"), ("1.234,56", "1234.56"), ("1,234,567.89", "1234567.89"),
    ("1,234", "1234.00"), ("12,5", "12.50"), ("0.005", "0.01"), ("-1.500.000", "-1500000.00"), ("(250,00)", "-250.00"),
    (1500, "1500.00"), (12.345, "12.35"), ("VND 99.000", "99000.00"),
])
def test_parse_money_decimal(raw, expected):
    value = svc.parse_money(raw)
    assert isinstance(value, Decimal) and str(value) == expected


def test_parse_money_empty_and_unlimited():
    assert svc.parse_money("-") is None and svc.parse_money("") is None and svc.parse_money(None) is None and svc.parse_money("abc") is None
    assert svc.parse_money("Không giới hạn") is None and svc.parse_money("Không giới hạn", unlimited_as_zero=True) == Decimal("0.00")


@pytest.mark.parametrize("raw,aid,name", [
    ("Tên TK\n123456789", "123456789", "Tên TK"), ("act_123456789012345", "123456789012345", None), ("123456789012345", "123456789012345", None),
    ("Shop 2024 - act_555666777888", "555666777888", "Shop 2024"), ("chỉ tên", None, "chỉ tên"), ("", None, None),
])
def test_split_account_text(raw, aid, name):
    assert svc.split_account_text(raw) == (aid, name)


def test_real_smit_v6_row_as_sent_by_extension_and_raw_strings(ctx):
    """Dòng thật SMIT V6: extension đã chuẩn hóa tiền; backend cũng chịu được chuỗi thô ('VND-TS', 'Đặt giới hạn')."""
    ext_row = {"account_id": "123456789012345", "name": "HT38(+7) 9/12 SAGA", "status_text": "Hoạt động", "balance": "76850.00",
               "spend": "1382379.00", "spend_cap": "0.00", "threshold": "9000000.00", "daily_limit": "6540051.00", "currency": "VND",
               "bm_info": "2K5 Nolimit agency\n826074935024906"}
    body = ctx.client.post(URL, json={"accounts": [ext_row]}, headers={"X-Bridge-Token": TOKEN}).json()
    assert (body["updated"], body["errors"], body["warnings"]) == (1, 0, [])
    ctx.db.expire_all()
    a = ctx.db.get(SyncedAdAccount, ctx.acc.id)
    assert (a.status_dot, a.currency, a.balance, a.total_spend, a.spend_cap, a.threshold, a.ad_trust_dsl) == (
        "LIVE", "VND", 76850.0, 1382379.0, 0.0, 9000000.0, 6540051.0)
    assert (a.owner_bm_id, a.owner_bm_name) == ("826074935024906", "2K5 Nolimit agency")
    raw = {"account": "HT38(+7) 9/12 SAGA\n123456789012345", "status_text": "Hoạt động", "balance": "154,59", "spend": "1.382.379",
           "spend_cap": "Đặt giới hạn", "daily_limit": "No limit", "currency": "VND-TS", "disable_reason": "-"}
    assert ctx.client.post(URL, json={"accounts": [raw]}, headers={"X-Bridge-Token": TOKEN}).json()["errors"] == 0
    ctx.db.expire_all()
    a = ctx.db.get(SyncedAdAccount, ctx.acc.id)
    assert (a.currency, a.balance, a.total_spend, a.spend_cap, a.ad_trust_dsl) == ("VND", 154.59, 1382379.0, 0.0, 0.0)
    assert a.customer_id == ctx.customer.id and a.owner_bm_id == "826074935024906"  # không ghi đè khi CRM đã có BM
