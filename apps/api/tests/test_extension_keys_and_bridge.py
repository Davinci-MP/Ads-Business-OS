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


def test_bridge_sync_saves_bms_pages_and_counts_shared_ad_accounts(db):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.customer import Customer
    from app.models.via import SyncedAdAccount, SyncedBM, SyncedPage, ViaProfile

    cust_old = Customer(name="OLD_OWNER", is_active=True)
    db.add(cust_old)
    db.commit()
    db.refresh(cust_old)

    via_old = ViaProfile(
        uid="888000111",
        profile_name="VIA OLD",
        profile_dir="profiles/via_old",
        user_agent="Mozilla/5.0",
        encrypted_credentials="enc_old",
    )
    db.add(via_old)
    db.flush()
    shared_acc = SyncedAdAccount(
        via_profile_id=via_old.id,
        act_id="999111001",
        name="Shared Account",
        account_status=1,
        customer_id=cust_old.id,
    )
    db.add(shared_acc)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        s_res = client.post("/api/v1/ext/keys", json={"label": "Key Full Sync", "role": "STAFF"})
        assert s_res.status_code == 200
        ext_key = s_res.json()["item"]["key_value"]

        sync_res = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": ext_key},
            json={
                "fb_uid": "888000222",
                "profile_name": "VIA NEW FULL",
                "ad_accounts": [
                    {"act_id": "999111001", "name": "Shared Account", "account_status": 1, "currency": "USD"},
                    {"act_id": "999111002", "name": "New Account", "account_status": 1, "currency": "USD"},
                ],
                "businesses": [
                    {"id": "777001", "name": "BM One", "verification_status": "verified", "created_time": "2023-05-01", "ad_account_count": 5},
                    {"id": "777002", "name": "BM Two", "verification_status": "not_verified", "created_time": "2024-01-01", "ad_account_count": 2},
                ],
                "pages": [
                    {"id": "666001", "name": "Page One", "category": "Shopping", "fan_count": 1200},
                    {"id": "666002", "name": "Page Two", "category": "Media", "fan_count": 300},
                ],
            },
        )
        assert sync_res.status_code == 200

        via_new = db.query(ViaProfile).filter(ViaProfile.uid == "888000222").one()
        assert via_new.ad_account_count == 2
        assert via_new.bm_count == 2
        assert via_new.page_count == 2

        # Không làm mất customer_id đã gán ở TKQC trùng
        db.refresh(shared_acc)
        assert shared_acc.customer_id == cust_old.id

        assert db.query(SyncedBM).filter(SyncedBM.via_profile_id == via_new.id).count() == 2
        assert db.query(SyncedPage).filter(SyncedPage.via_profile_id == via_new.id).count() == 2
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SyncedPage).filter(SyncedPage.page_id.in_(["666001", "666002"])).delete(synchronize_session=False)
        db.query(SyncedBM).filter(SyncedBM.bm_id.in_(["777001", "777002"])).delete(synchronize_session=False)
        db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id.in_(["999111001", "999111002"])).delete(synchronize_session=False)
        db.query(ViaProfile).filter(ViaProfile.uid.in_(["888000111", "888000222"])).delete(synchronize_session=False)
        from app.models.extension_auth import ExtensionAccessKey
        db.query(ExtensionAccessKey).filter(ExtensionAccessKey.label == "Key Full Sync").delete(synchronize_session=False)
        db.query(Customer).filter(Customer.id == cust_old.id).delete()
        db.commit()


def test_bridge_sync_batch_250_accounts_20_bms_20_pages(db):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.extension_auth import ExtensionAccessKey
    from app.models.via import SyncedAdAccount, SyncedBM, SyncedPage, ViaProfile

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        k_res = client.post("/api/v1/ext/keys", json={"label": "Key Batch 250", "role": "STAFF"})
        assert k_res.status_code == 200
        ext_key = k_res.json()["item"]["key_value"]

        accs = [
            {
                "act_id": f"88000{i:04d}",
                "name": f"Batch Account {i}",
                "account_status": 1,
                "currency": "USD",
                "amount_spent": float(i * 10),
                "balance": 50.0,
                "ad_trust_dsl": 250.0,
            }
            for i in range(250)
        ]
        bms = [
            {"id": f"77000{i:03d}", "name": f"Batch BM {i}", "verification_status": "verified"}
            for i in range(20)
        ]
        pages = [
            {"id": f"66000{i:03d}", "name": f"Batch Page {i}", "fan_count": i * 100}
            for i in range(20)
        ]

        res = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": ext_key},
            json={
                "fb_uid": "888999000",
                "profile_name": "VIA BATCH 250",
                "ad_accounts": accs,
                "businesses": bms,
                "pages": pages,
            },
        )
        assert res.status_code == 200
        assert res.json()["ok"] is True

        via = db.query(ViaProfile).filter(ViaProfile.uid == "888999000").one()
        assert via.ad_account_count == 250
        assert via.bm_count == 20
        assert via.page_count == 20
        assert db.query(SyncedAdAccount).filter(SyncedAdAccount.via_profile_id == via.id).count() == 250
        assert db.query(SyncedBM).filter(SyncedBM.via_profile_id == via.id).count() == 20
        assert db.query(SyncedPage).filter(SyncedPage.via_profile_id == via.id).count() == 20
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SyncedPage).filter(SyncedPage.page_id.like("66000%")).delete(synchronize_session=False)
        db.query(SyncedBM).filter(SyncedBM.bm_id.like("77000%")).delete(synchronize_session=False)
        db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id.like("88000%")).delete(synchronize_session=False)
        db.query(ViaProfile).filter(ViaProfile.uid == "888999000").delete(synchronize_session=False)
        db.query(ExtensionAccessKey).filter(ExtensionAccessKey.label == "Key Batch 250").delete(synchronize_session=False)
        db.commit()


def test_holder_via_ids_shared_account_no_duplicate_and_filter_both(db):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.extension_auth import ExtensionAccessKey
    from app.models.via import SyncedAdAccount, ViaProfile

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        k_res = client.post("/api/v1/ext/keys", json={"label": "Key Holder Test", "role": "STAFF"})
        assert k_res.status_code == 200
        ext_key = k_res.json()["item"]["key_value"]

        # VIA A sync act_123000
        r1 = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": ext_key},
            json={
                "fb_uid": "700001",
                "profile_name": "VIA A",
                "ad_accounts": [{"act_id": "123000", "name": "Shared TK", "account_status": 1, "currency": "USD", "amount_spent": 100.0}],
            },
        )
        assert r1.status_code == 200
        via_a_id = r1.json()["via_id"]

        # VIA B sync cùng act_123000
        r2 = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": ext_key},
            json={
                "fb_uid": "700002",
                "profile_name": "VIA B",
                "ad_accounts": [{"act_id": "123000", "name": "Shared TK", "account_status": 1, "currency": "USD", "amount_spent": 150.0}],
            },
        )
        assert r2.status_code == 200
        via_b_id = r2.json()["via_id"]

        # Chỉ có 1 dòng act_123000 trong DB (không nhân đôi chi tiêu)
        rows = db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "123000").all()
        assert len(rows) == 1
        assert rows[0].amount_spent == 150.0

        # Lọc theo via_id của VIA A hay VIA B đều trả về 123000
        res_a = client.get(f"/api/v1/adscheck/data?via_id={via_a_id}")
        res_b = client.get(f"/api/v1/adscheck/data?via_id={via_b_id}")
        assert "123000" in {x["act_id"] for x in res_a.json()["items"]}
        assert "123000" in {x["act_id"] for x in res_b.json()["items"]}
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "123000").delete(synchronize_session=False)
        db.query(ViaProfile).filter(ViaProfile.uid.in_(["700001", "700002"])).delete(synchronize_session=False)
        db.query(ExtensionAccessKey).filter(ExtensionAccessKey.label == "Key Holder Test").delete(synchronize_session=False)
        db.commit()


def test_bridge_sync_auto_assigns_c4_from_public_sheet_url(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.customer import Customer
    from app.models.extension_auth import ExtensionAccessKey
    from app.models.via import SyncedAdAccount, ViaProfile

    cust = Customer(
        name="HUNTER_C4_TEAM",
        public_sheet_url="https://docs.google.com/spreadsheets/d/TEAM_SHEET_C4/edit#gid=555",
        is_active=True,
    )
    db.add(cust)
    db.commit()
    db.refresh(cust)

    def fake_direct_tab(customer, **kwargs):
        if customer.id == cust.id:
            return {"tab": {"c4_act_ids": ["999000111"]}}
        return {"tab": {"c4_act_ids": []}}

    monkeypatch.setattr("app.services.customer_sheets.read_customer_direct_sheet_tab", fake_direct_tab)

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        k_res = client.post("/api/v1/ext/keys", json={"label": "Key C4 Auto", "role": "STAFF"})
        assert k_res.status_code == 200
        ext_key = k_res.json()["item"]["key_value"]

        sync_res = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Extension-Key": ext_key},
            json={
                "fb_uid": "700009",
                "profile_name": "VIA C4",
                "ad_accounts": [
                    {"act_id": "999000111", "name": "TKQC C4 Auto", "account_status": 1, "currency": "USD"}
                ],
            },
        )
        assert sync_res.status_code == 200
        assert sync_res.json()["auto_assigned_to_customers"] >= 1

        acc = db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "999000111").one()
        assert acc.customer_id == cust.id
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "999000111").delete(synchronize_session=False)
        db.query(ViaProfile).filter(ViaProfile.uid == "700009").delete(synchronize_session=False)
        db.query(ExtensionAccessKey).filter(ExtensionAccessKey.label == "Key C4 Auto").delete(synchronize_session=False)
        db.query(Customer).filter(Customer.id == cust.id).delete()
        db.commit()
