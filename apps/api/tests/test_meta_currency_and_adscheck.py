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


def test_adscheck_spend_cap_endpoint_sets_and_clears_cap(db):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.via import SyncedAdAccount, ViaProfile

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
