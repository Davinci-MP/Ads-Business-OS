"""Kiểm thử chuẩn offset tiền tệ Meta (VND=1, USD=100) cho amount_spent, balance, adtrust_dsl, threshold_amount và thẻ."""

from app.connectors.meta import MetaAdsConnector
from app.services.via_manager import normalize_adtrust_dsl, normalize_amount


def test_meta_billing_health_vnd_va_usd_offset_chuan(monkeypatch):
    connector = MetaAdsConnector(token_map={"act_111": "tok_1", "act_222": "tok_2"}, use_mock=False)

    def fake_graph_get(path, params):
        if path == "act_111":
            return {
                "id": "act_111",
                "account_id": "111",
                "name": "TK VND",
                "account_status": 1,
                "disable_reason": 0,
                "currency": "VND",
                "amount_spent": "1500000",
                "balance": "500000",
                "spend_cap": "10000000",
                "adtrust_dsl": "-1",
                "adspaymentcycle": {"data": [{"threshold_amount": "2000000"}]},
                "funding_source_details": {"id": "f1", "display_string": "VISA *1234", "type": 1},
                "insights": {"data": [{"spend": "250000"}]},
            }
        return {
            "id": "act_222",
            "account_id": "222",
            "name": "TK USD",
            "account_status": 1,
            "disable_reason": 0,
            "currency": "USD",
            "amount_spent": "12345",
            "balance": "6789",
            "spend_cap": "50000",
            "adtrust_dsl": "250",
            "adspaymentcycle": {"data": [{"threshold_amount": "10000"}]},
            "funding_source_details": {"id": "f2", "display_string": "MASTERCARD *5678", "type": 1},
            "insights": {"data": [{"spend": "42.50"}]},
        }

    monkeypatch.setattr(connector, "_graph_get_object", fake_graph_get)

    vnd = connector.get_ad_account_billing_health("act_111")
    assert vnd["currency"] == "VND"
    assert vnd["amount_spent"] == 1500000.0
    assert vnd["balance"] == 500000.0
    assert vnd["spend_cap"] == 10000000.0
    assert vnd["adtrust_dsl"] == -1.0
    assert vnd["billing_threshold"] == 2000000.0
    assert vnd["card_display"] == "VISA *1234"
    assert vnd["spend_today"] == 250000.0

    usd = connector.get_ad_account_billing_health("act_222")
    assert usd["currency"] == "USD"
    assert usd["amount_spent"] == 123.45
    assert usd["balance"] == 67.89
    assert usd["spend_cap"] == 500.0
    assert usd["adtrust_dsl"] == 250.0  # không bị chia 100
    assert usd["billing_threshold"] == 100.0
    assert usd["card_display"] == "MASTERCARD *5678"
    assert usd["spend_today"] == 42.5


def test_via_manager_normalize_amount_va_adtrust_dsl():
    assert normalize_amount("1500000", "VND") == 1500000.0
    assert normalize_amount("12345", "USD") == 123.45
    assert normalize_adtrust_dsl("-1") == -1.0
    assert normalize_adtrust_dsl("250") == 250.0
    assert normalize_adtrust_dsl("5000000") == 5000000.0


def test_get_ad_account_billing_health_extended_fields_and_400_fallback(monkeypatch):
    from app.connectors.meta import MetaAdsConnector, MetaAPIError

    conn = MetaAdsConnector(access_token="fixture_tok", use_mock=False)
    calls = []

    def _fake_get(path, params):
        calls.append(params["fields"])
        if "insights.date_preset" in params["fields"]:
            return {
                "id": "act_777001",
                "account_id": "777001",
                "name": "BM USD Account",
                "account_status": 2,
                "disable_reason": 3,
                "currency": "USD",
                "amount_spent": "15000",   # 150.00 USD
                "balance": "2500",         # 25.00 USD
                "spend_cap": "100000",     # 1000.00 USD
                "adtrust_dsl": -1,
                "created_time": "2024-05-10T08:00:00+0000",
                "business_country_code": "US",
                "timezone_name": "America/Los_Angeles",
                "timezone_offset_hours_utc": -8,
                "owner_business": {"id": "111", "name": "Owner BM"},
                "business": {"id": "222", "name": "Linked BM"},
                "adspaymentcycle": {"data": [{"threshold_amount": "10000", "next_billing_date": "2026-12-10"}]},
                "users": {"summary": {"total_count": 4}},
                "insights": {"data": [{"spend": "12.50"}]},
            }
        raise MetaAPIError("unexpected")

    monkeypatch.setattr(conn, "_graph_get_object", _fake_get)
    res = conn.get_ad_account_billing_health("act_777001")
    assert res["account_type"] == "BUSINESS"
    assert res["owner_bm_id"] == "111"
    assert res["owner_bm_name"] == "Owner BM"
    assert res["linked_bm_id"] == "222"
    assert res["linked_bm_name"] == "Linked BM"
    assert res["disable_reason"] == 3
    assert res["business_country_code"] == "US"
    assert res["admin_count"] == 4
    assert res["billing_threshold"] == 100.0
    assert res["threshold_remaining"] == 75.0   # 100.00 - 25.00
    assert res["spend_cap"] == 1000.0
    assert res["spend_cap_remaining"] == 850.0  # 1000.00 - 150.00
    assert res["next_bill_date"] == "2026-12-10"
    assert res["days_to_due"] is not None

    # Kiểm tra fallback khi sub-field insights/users bị 400 -> vẫn giữ các trường lõi
    def _fake_get_400(path, params):
        if "insights.date_preset" in params["fields"] or "adspaymentcycle" in params["fields"]:
            raise MetaAPIError("Unsupported get request", status_code=400)
        return {
            "id": "act_777002",
            "account_id": "777002",
            "name": "Personal Fallback",
            "account_status": 1,
            "disable_reason": 0,
            "currency": "VND",
            "amount_spent": "500000",
            "balance": "100000",
            "spend_cap": "0",
            "adtrust_dsl": 2500000,
            "created_time": "2025-01-01T00:00:00+0000",
            "business_country_code": "VN",
            "timezone_name": "Asia/Ho_Chi_Minh",
            "timezone_offset_hours_utc": 7,
        }

    monkeypatch.setattr(conn, "_graph_get_object", _fake_get_400)
    res_fb = conn.get_ad_account_billing_health("act_777002")
    assert res_fb["account_type"] == "PERSONAL"
    assert res_fb["owner_bm_id"] is None
    assert res_fb["business_country_code"] == "VN"
    assert res_fb["adtrust_dsl"] == 2500000.0
    assert res_fb["spend_cap"] is None


def test_adscheck_spend_cap_endpoint_sets_and_clears_cap(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.via import SyncedAdAccount, ViaProfile
    from app.core.config import settings
    from app.services import meta_tokens

    monkeypatch.setattr(settings, "meta_writes_enabled", True)
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "555444333")
    connector = MetaAdsConnector(use_mock=True)
    monkeypatch.setattr(meta_tokens, "build_job_connector", lambda db: connector)

    via = ViaProfile(
        uid="888777666",
        profile_name="VIA SPEND CAP",
        profile_dir="via_cap_dir",
        user_agent="Mozilla/5.0",
        encrypted_credentials="fixture_enc",
    )
    db.add(via)
    db.flush()
    acc = SyncedAdAccount(
        via_profile_id=via.id,
        act_id="555444333",
        name="TK SPEND CAP",
        account_status=1,
        status_dot="LIVE",
        currency="USD",
        amount_spent=200.0,
        total_spend=200.0,
        spend_cap=0.0,
    )
    db.add(acc)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        res_set = client.post(
            "/api/v1/adscheck/accounts/555444333/spend-cap",
            json={"spend_cap": 1500},
        )
        assert res_set.status_code == 200
        body = res_set.json()
        assert body["ok"] is True
        assert body["account"]["spend_cap"] == 1500.0
        assert body["account"]["spend_cap_remaining"] == 1300.0

        res_clear = client.post(
            "/api/v1/adscheck/accounts/555444333/spend-cap",
            json={"spend_cap": 0},
        )
        assert res_clear.status_code == 200
        assert res_clear.json()["account"]["spend_cap"] == 0.0
        assert res_clear.json()["account"]["spend_cap_remaining"] is None
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SyncedAdAccount).filter(SyncedAdAccount.id == acc.id).delete()
        db.query(ViaProfile).filter(ViaProfile.id == via.id).delete()
        db.commit()


def test_bridge_token_syncs_via_and_ad_accounts_and_rejects_sensitive_routes(db):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.via import SyncedAdAccount, ViaProfile

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)

        # 1. Admin lấy VIA Bridge Token
        tok_res = client.get("/api/v1/vias/bridge-token")
        assert tok_res.status_code == 200
        bridge_token = tok_res.json()["bridge_token"]
        assert bridge_token.startswith("adsos_br_")

        # 2. Sai X-Bridge-Token bị từ chối 401
        bad_res = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Bridge-Token": "wrong_token"},
            json={"fb_uid": "999888777", "ad_accounts": []},
        )
        assert bad_res.status_code == 401

        # 3. Đúng X-Bridge-Token đồng bộ VIA + đầy đủ trường SyncedAdAccount
        sync_res = client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Bridge-Token": bridge_token},
            json={
                "fb_uid": "999888777",
                "profile_name": "VIA Bridge Test",
                "cookie": "c_user=999888777; xs=test_xs_val",
                "eaab_token": "EAAB_test_token_1234567890",
                "ad_accounts": [
                    {
                        "act_id": "777666555",
                        "name": "TKQC Bridge Full",
                        "account_status": 1,
                        "currency": "USD",
                        "ad_trust_dsl": 250.0,
                        "threshold_amount": 500.0,
                        "funding_source_summary": "VISA •••• 4242",
                        "amount_spent": 120.5,
                        "balance": 80.0,
                        "spend_cap": 1000.0,
                        "spend_today": 25.0,
                        "admin_count": 3,
                        "created_time_meta": "2025-01-15T10:00:00+0000",
                        "owner_bm_id": "111222333",
                        "owner_bm_name": "BM Owner Test",
                        "linked_bm_id": "444555666",
                        "linked_bm_name": "BM Linked Test",
                        "disable_reason_code": 0,
                        "business_country_code": "VN",
                        "timezone_name": "Asia/Ho_Chi_Minh",
                    }
                ],
            },
        )
        assert sync_res.status_code == 200
        assert sync_res.json()["ok"] is True

        via = db.query(ViaProfile).filter(ViaProfile.uid == "999888777").one()
        acc = db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "777666555").one()
        assert acc.via_profile_id == via.id
        assert acc.ad_trust_dsl == 250.0
        assert acc.threshold_amount == 500.0
        assert acc.funding_source_summary == "VISA •••• 4242"
        assert acc.amount_spent == 120.5
        assert acc.balance == 80.0
        assert acc.spend_cap == 1000.0
        assert acc.spend_today == 25.0
        assert acc.admin_count == 3
        assert acc.owner_bm_id == "111222333"
        assert acc.linked_bm_id == "444555666"
        assert acc.business_country_code == "VN"

        # 4. Fallback scan hoạt động với X-Bridge-Token
        fb_res = client.post(
            "/api/v1/adscheck/bridge-fallback-scan",
            headers={"X-Bridge-Token": bridge_token},
            json={"via_uid": "999888777"},
        )
        assert fb_res.status_code == 200
        assert fb_res.json()["ok"] is True
        assert fb_res.json()["count"] >= 1

        # 5. Bridge Token bị từ chối 401/403 ở các endpoint JWT & quản trị từ remote IP
        auth_me = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {bridge_token}", "X-Bridge-Token": bridge_token},
        )
        assert auth_me.status_code in (401, 403)

        remote_client = TestClient(app, client=("203.0.113.10", 50000))
        # Remote IP với X-Bridge-Token vẫn gọi được bridge-sync
        remote_bridge = remote_client.post(
            "/api/v1/vias/bridge-sync",
            headers={"X-Bridge-Token": bridge_token},
            json={"fb_uid": "999888777", "ad_accounts": []},
        )
        assert remote_bridge.status_code == 200

        # Remote IP với Bridge Token bị từ chối 401/403 ở các endpoint nhạy cảm khác
        for sensitive_path in (
            "/api/v1/vias",
            "/api/v1/vias/bridge-token",
            "/api/v1/ext/keys",
            "/api/v1/auth/me",
        ):
            resp = remote_client.get(
                sensitive_path,
                headers={
                    "Authorization": f"Bearer {bridge_token}",
                    "X-Bridge-Token": bridge_token,
                },
            )
            assert resp.status_code in (401, 403), f"{sensitive_path} returned {resp.status_code}"
        remote_client.close()

        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "777666555").delete()
        db.query(ViaProfile).filter(ViaProfile.uid == "999888777").delete()
        db.commit()
