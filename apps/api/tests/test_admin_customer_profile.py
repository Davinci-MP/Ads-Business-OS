from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import get_db
from app.main import app
from app.models import Customer, AuditLog
from app.services.accounts import AccountError, create_customer, update_customer_profile


def test_customer_profile_defaults_and_exact_custom_fee_are_audited(db):
    customer = create_customer(db, "Khách giao diện")
    db.flush()
    assert customer.fee_rate == Decimal("0.04")
    created = db.scalar(select(AuditLog).where(AuditLog.action == "customer_created", AuditLog.entity_id == "Khách giao diện"))
    assert created.detail["fee_rate"] == "0.04"
    update_customer_profile(db, customer.id, "Khách đã sửa", "-100123", "@khach", Decimal("0.045"))
    assert customer.fee_rate == Decimal("0.045")
    assert customer.telegram_username == "khach"
    assert db.scalar(select(AuditLog).where(AuditLog.action == "customer_profile_updated")) is not None


@pytest.mark.parametrize("rate", ["-0.01", "1.01", "NaN"])
def test_invalid_fee_never_changes_customer(db, rate):
    customer = create_customer(db, "Phí giữ nguyên")
    with pytest.raises(AccountError):
        update_customer_profile(db, customer.id, "Tên mới", None, None, Decimal(rate))
    assert customer.name == "Phí giữ nguyên"
    assert customer.fee_rate == Decimal("0.04")


def test_duplicate_customer_name_keeps_existing_profile(db):
    create_customer(db, "Tên đã tồn tại")
    customer = create_customer(db, "Tên giữ lại")
    with pytest.raises(AccountError):
        update_customer_profile(db, customer.id, "Tên đã tồn tại", None, None, Decimal("0.05"))
    assert customer.name == "Tên giữ lại"


def test_telegram_chat_id_cannot_be_shared_by_active_customers(db):
    create_customer(db, "Khách đã liên kết", telegram_chat_id="70003501", telegram_username="khach_lien_ket")
    other = create_customer(db, "Khách chưa liên kết")
    with pytest.raises(AccountError, match="Telegram Chat ID đã được gắn"):
        create_customer(db, "Khách trùng liên kết", telegram_chat_id=" 70003501 ")
    with pytest.raises(AccountError, match="Telegram Chat ID đã được gắn"):
        update_customer_profile(db, other.id, other.name, "70003501", "khach_khac", other.fee_rate)
    assert other.telegram_chat_id is None


def test_customer_profile_api_validates_and_serializes_decimal(db, admin_headers):
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app, headers=admin_headers)
        response = client.post("/api/v1/customers", json={
            "name":"Khách API UI", "fee_rate":"0.045", "telegram_username":"@api_ui",
            "sheet_url":"https://docs.google.com/spreadsheets/d/12345678901234567890/edit",
            "sheet_tab_name":"JOKER", "sync_time":"09:15",
        })
        assert response.status_code == 200
        customer_id = response.json()["customer_id"]
        response = client.patch(f"/api/v1/customers/{customer_id}", json={"name":"Khách API UI mới", "fee_rate":"0.05"})
        assert response.status_code == 200
        profile = next(c for c in client.get("/api/v1/customers").json() if c["id"] == customer_id)
        assert Decimal(profile["fee_rate"]) == Decimal("0.05")
        assert profile["sheet_tab_name"] is None
        assert profile["sync_time"] is None
        assert client.patch(f"/api/v1/customers/{customer_id}", json={"name":"x","fee_rate":"2"}).status_code == 422
        assert db.get(Customer, customer_id).fee_rate == Decimal("0.05")
        deleted = client.delete(f"/api/v1/customers/{customer_id}")
        assert deleted.status_code == 200
        assert db.get(Customer, customer_id).is_active is False
        assert client.post("/api/v1/customers", json={"name":"Không được tạo"},
                           headers={"origin":"https://example.invalid", "Authorization":""}).status_code in (401, 403)
    finally:
        client.close()
        app.dependency_overrides.clear()


def test_list_customers_filters_by_telegram_linked_status(db, admin_headers):
    """Lọc trạng thái Telegram: chat_id chính, chỉ liên hệ phụ có chat_id, và chưa liên kết."""
    import json

    linked_primary = Customer(name="TGFilter Chat ID Chính", telegram_chat_id="7100001",
                              telegram_username="tgfilter_primary")
    linked_extra_only = Customer(name="TGFilter Chỉ Liên Hệ Phụ",
                                 extra_telegram_contacts_json=json.dumps([{"chat_id": "7100002", "username": "tgf_extra"}]))
    unlinked_username_only = Customer(name="TGFilter Chỉ Username",
                                      telegram_username="tgfilter_username_only")
    unlinked_none = Customer(name="TGFilter Chưa Có Gì")
    db.add_all([linked_primary, linked_extra_only, unlinked_username_only, unlinked_none])
    db.commit()
    mine = {linked_primary.id, linked_extra_only.id, unlinked_username_only.id, unlinked_none.id}
    linked_ids = {linked_primary.id, linked_extra_only.id}
    unlinked_ids = {unlinked_username_only.id, unlinked_none.id}

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app, headers=admin_headers)

        def ids_and_flags(params):
            rows = client.get("/api/v1/customers", params=params).json()
            return ({r["id"] for r in rows if r["id"] in mine},
                    {r["id"]: r["telegram_linked"] for r in rows if r["id"] in mine})

        all_ids, all_flags = ids_and_flags({})
        assert mine <= all_ids  # None => trả tất cả như cũ
        assert all(all_flags[i] is True for i in linked_ids)
        assert all(all_flags[i] is False for i in unlinked_ids)

        unlinked_seen, _ = ids_and_flags({"telegram_linked": "false"})
        assert unlinked_seen & mine == unlinked_ids  # chỉ khách chưa liên kết (kể cả chỉ có @username)

        linked_seen, _ = ids_and_flags({"telegram_linked": "true"})
        assert linked_seen & mine == linked_ids  # khách có chat_id chính hoặc liên hệ phụ hợp lệ
    finally:
        client.close()
        app.dependency_overrides.clear()


def test_list_customers_includes_new_customer_without_ad_accounts(db, admin_headers):
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app, headers=admin_headers)
        created = client.post("/api/v1/customers", json={
            "name": "Khách Mới Chưa Gán TKQC",
            "telegram_username": "@khach_moi_chua_gan",
            "telegram_chat_id": "99887766",
            "fee_rate": "0.04",
        })
        assert created.status_code == 200
        cid = created.json()["customer_id"]

        rows = client.get("/api/v1/customers").json()
        found = next((c for c in rows if c["id"] == cid), None)
        assert found is not None
        assert found["name"] == "Khách Mới Chưa Gán TKQC"
        assert found["telegram_username"] == "khach_moi_chua_gan"
        assert found["telegram_chat_id"] == "99887766"
        assert found["is_active"] is True
    finally:
        client.close()
        app.dependency_overrides.clear()
