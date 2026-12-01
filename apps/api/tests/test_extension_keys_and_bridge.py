"""Kiểm thử ExtensionAccessKey (1 Key cá nhân dùng nhiều Profile) & Thin Bridge."""

from __future__ import annotations


def test_extension_keys_verify_sync_customer_isolation_and_lock(db):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.customer import Customer
    from app.models.extension_auth import ExtensionAccessKey
    from app.models.staff import StaffMember
    from app.models.via import SyncedAdAccount, ViaProfile

    cust = Customer(name="HUNTER", is_active=True)
    staff = StaffMember(name="NV TEST", status="ACTIVE")
    db.add_all([cust, staff])
    db.commit()
    db.refresh(cust)
    db.refresh(staff)

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        # 1. Tạo Key Khách hàng & Key Nhân viên
        c_res = client.post("/api/v1/ext/keys", json={"customer_id": cust.id})
        assert c_res.status_code == 200
        cust_key = c_res.json()["item"]["key_value"]
        assert cust_key.startswith("adsos_ext_")

        s_res = client.post("/api/v1/ext/keys", json={"staff_id": staff.id})
        assert s_res.status_code == 200
        staff_key = s_res.json()["item"]["key_value"]
        assert staff_key.startswith("adsos_ext_")

        # 2. Verify cùng 1 Key nhiều lần đều thành công (nhiều Chrome Profile)
        for _ in range(2):
            v1 = client.post("/api/v1/ext/verify-key", headers={"X-Extension-Key": cust_key})
            assert v1.status_code == 200
            body = v1.json()
            assert body["valid"] is True
            assert body["role"] == "CUSTOMER"
            assert body["customer_id"] == cust.id
            assert body["can_sync_crm"] is True
            assert body["can_api_fallback"] is True
            assert body["can_spend_cap"] is True
            assert body["can_export_csv"] is True

        key_row = db.query(ExtensionAccessKey).filter(ExtensionAccessKey.key_value == cust_key).one()
        assert key_row.use_count == 2

        # 3. Key Khách hàng sync -> tự gán customer_id cho TKQC mới
        sync_c = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": cust_key},
            json={
                "fb_uid": "100001111",
                "profile_name": "VIA HUNTER",
                "ad_accounts": [
                    {
                        "act_id": "111000111",
                        "name": "TKQC HUNTER",
                        "account_status": 1,
                        "currency": "USD",
                        "ad_trust_dsl": 500.0,
                        "threshold_amount": 250.0,
                        "funding_source_summary": "VISA •••• 1111",
                    }
                ],
            },
        )
        assert sync_c.status_code == 200
        acc_c = db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "111000111").one()
        assert acc_c.customer_id == cust.id

        # 4. Key Nhân viên sync thành công
        sync_s = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": staff_key},
            json={
                "fb_uid": "100002222",
                "profile_name": "VIA NV",
                "ad_accounts": [
                    {
                        "act_id": "222000222",
                        "name": "TKQC NV",
                        "account_status": 1,
                        "currency": "USD",
                    }
                ],
            },
        )
        assert sync_s.status_code == 200
        acc_s = db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "222000222").one()
        assert acc_s.customer_id is None

        # 5. /adscheck/data với Key Khách hàng chỉ thấy TKQC của khách đó
        data_c = client.get("/api/v1/adscheck/data", headers={"X-Extension-Key": cust_key})
        assert data_c.status_code == 200
        act_ids_c = {item["act_id"] for item in data_c.json()["items"]}
        assert "111000111" in act_ids_c
        assert "222000222" not in act_ids_c

        # 6. Khóa Customer.is_active = False -> Key bị 403
        cust.is_active = False
        db.commit()
        locked_v = client.post("/api/v1/ext/verify-key", headers={"X-Extension-Key": cust_key})
        assert locked_v.status_code == 403
        locked_s = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": cust_key},
            json={"fb_uid": "100001111", "ad_accounts": []},
        )
        assert locked_s.status_code == 403

        # 7. X-Extension-Key bị từ chối ở các endpoint quản trị / JWT
        remote_client = TestClient(app, client=("203.0.113.99", 50000))
        for sensitive_path in ("/api/v1/auth/me", "/api/v1/vias", "/api/v1/ext/keys", "/api/v1/vias/bridge-token"):
            resp = remote_client.get(
                sensitive_path,
                headers={"Authorization": f"Bearer {staff_key}", "X-Extension-Key": staff_key},
            )
            assert resp.status_code in (401, 403), f"{sensitive_path} returned {resp.status_code}"
        remote_client.close()
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id.in_(["111000111", "222000222"])).delete(synchronize_session=False)
        db.query(ViaProfile).filter(ViaProfile.uid.in_(["100001111", "100002222"])).delete(synchronize_session=False)
        db.query(ExtensionAccessKey).filter(
            (ExtensionAccessKey.customer_id == cust.id) | (ExtensionAccessKey.staff_id == staff.id)
        ).delete(synchronize_session=False)
        db.query(StaffMember).filter(StaffMember.id == staff.id).delete()
        db.query(Customer).filter(Customer.id == cust.id).delete()
        db.commit()
