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
