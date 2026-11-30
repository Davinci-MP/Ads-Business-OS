import base64
import hashlib
import json
import logging

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient

from app.api.v1.pingpong_webhooks import _MAX_BODY_BYTES
from app.core.config import settings
from app.main import app

PATH = "/api/v1/webhooks/pingpong"


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def webhook_client(signing_key, monkeypatch):
    key = signing_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setattr(settings, "pingpong_webhook_public_key", base64.b64encode(key).decode())
    # Alembic configures logging in-process during tests, unlike the deployed server.
    monkeypatch.setattr(logging.getLogger("uvicorn.error"), "disabled", False)
    return TestClient(app)


def signed_headers(key, topic, body):
    signature = key.sign(body, padding.PKCS1v15(), hashes.SHA1())
    return {
        "topic": topic,
        "sign": base64.b64encode(signature).decode(),
        "Content-Type": "application/json; charset=utf-8",
    }


@pytest.mark.parametrize(("topic", "event", "payload"), [
    ("vcc-transfer", "transfer", {"transfer_in_id": "fixture-card", "amount": "100", "currency": "USD"}),
    ("vcc-auth-transaction", "auth_transaction", {"authorization_id": "fixture-auth", "authorization_status": "APPROVED"}),
    ("vcc-auth-transaction", "auth_transaction", {"authorizationId": "fixture-auth", "authorizationStatus": "DECLINED"}),
    ("vcc-card-operate", "card_operate", {"record_id": "fixture-record", "card_number": "111111***9350"}),
    ("vcc-open-card", "open_card", {"order_id": "fixture-order", "pp_card_id": ["fixture-card"]}),
])
def test_acknowledges_signed_issuing_topics_without_jwt(webhook_client, signing_key, topic, event, payload, caplog):
    body = json.dumps(payload, indent=2).encode()
    headers = signed_headers(signing_key, topic, body)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        response = webhook_client.post(PATH, content=body, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.content == b"success"
    assert f"event={event} body_sha256={hashlib.sha256(body).hexdigest()}" in caplog.text
    assert "fixture-" not in caplog.text and "111111***9350" not in caplog.text
    assert headers["sign"] not in caplog.text


def test_pem_key_and_exact_body_signature(webhook_client, signing_key, monkeypatch):
    pem = signing_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setattr(settings, "pingpong_webhook_public_key", pem.decode())
    body = b'{"order_id":"fixture-order"}'
    headers = signed_headers(signing_key, "vcc-open-card", body)
    assert webhook_client.post(PATH, content=body, headers=headers).status_code == 200
    assert webhook_client.post(PATH, content=body + b"\n", headers=headers).status_code == 401
    assert webhook_client.post(PATH, content=body, headers={**headers, "sign": "!"}).status_code == 401
    assert webhook_client.post(PATH, content=body, headers={"topic": "vcc-open-card"}).status_code == 401


@pytest.mark.parametrize(("body", "topic", "status"), [
    (b"not-json", "vcc-open-card", 400),
    (b'{"authorization_id":"fixture-auth"}', "vcc-open-card", 400),
    (b'{"order_id":"fixture-order"}', "unknown", 400),
    (b" " * (_MAX_BODY_BYTES + 1), "vcc-open-card", 413),
], ids=["invalid-json", "wrong-topic-body", "unknown-topic", "oversized-body"])
def test_rejects_bad_signed_payloads(webhook_client, signing_key, body, topic, status):
    response = webhook_client.post(PATH, content=body, headers=signed_headers(signing_key, topic, body))
    assert response.status_code == status


@pytest.mark.parametrize("public_key", ["", "invalid-public-key"])
def test_fails_closed_without_valid_public_key(webhook_client, signing_key, public_key, monkeypatch):
    monkeypatch.setattr(settings, "pingpong_webhook_public_key", public_key)
    body = b'{"order_id":"fixture-order"}'
    response = webhook_client.post(PATH, content=body, headers=signed_headers(signing_key, "vcc-open-card", body))
    assert response.status_code == 503
