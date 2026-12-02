from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.models.customer import utcnow
from app.models.staff import StaffUser
from app.models.staff import StaffAuditLog
from app.models.app_setting import AppSetting
from app.models.via import ViaProfile
from app.services.meta_review import save_review_token
from app.services import meta_access_tier as tier
from app.connectors.meta import MetaAdsConnector, MetaAPIError
from app.connectors.telegram import TelegramBotConnector


@pytest.fixture
def tier_db(db, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "staging")
    monkeypatch.setattr(settings, "facebook_app_id", "fixture-tier-app")
    via = ViaProfile(uid=f"tier-{uuid4().hex}", profile_name="OAuth", profile_dir="fixture", user_agent="test", encrypted_credentials="")
    staff = StaffUser(username=f"tier-{uuid4().hex}", full_name="Fixture", password_hash="fixture", role="OWNER", is_active=True)
    db.add_all([via, staff]); db.commit()
    token = f"fixture-official-{via.uid}"
    save_review_token(db, via.id, token, utcnow() + timedelta(days=30)); db.commit()
    tier.save(db, tier.STATE_KEY, {})
    yield db, via, staff
    db.query(AppSetting).filter(AppSetting.key.in_([f"META_REVIEW_OAUTH_{via.id}", f"META_ACCESS_OAUTH_{via.id}"])).delete()
    db.query(StaffAuditLog).filter(StaffAuditLog.staff_id == staff.id).delete()
    db.delete(via); db.delete(staff); db.commit()


def exercise(tier_db, handler, count=10, sleep=lambda _: None):
    db, via, staff = tier_db
    state = tier.start(db, staff.id, count, 2)
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    tier.run(state["run_id"], session_factory=factory,
        client_factory=lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs), sleep=sleep)
    return tier.status(db)


def discovery():
    return httpx.Response(200, json={"data": [
        {"id": "act_123", "account_status": 1, "user_tasks": ["ANALYZE"]},
        {"id": "act_222", "account_status": 2, "user_tasks": ["MANAGE"]},
        {"id": "act_333", "account_status": 1, "user_tasks": []}]})


def test_safe_gets_only_live_accessible_accounts_and_exact_counter(tier_db):
    calls = []
    def handler(req):
        calls.append(req)
        assert req.method == "GET"
        assert "funding" not in req.url.params["fields"] and "adspaymentcycle" not in req.url.params["fields"]
        if req.url.path.endswith("/me/adaccounts"):
            return discovery()
        assert "/act_123/" in req.url.path
        return httpx.Response(200, json={"data": []})
    result = exercise(tier_db, handler)
    assert result["total"] == len(calls) == 10
    assert result["successful"] == 10 and result["failed"] == 0 and result["success_rate"] == "100.00"
    assert result["status"] == "COMPLETED" and result["last_account"] == "123"


@pytest.mark.parametrize(("http", "code"), [(400, 100), (403, 200), (400, 17), (400, 80004), (400, 190)])
def test_cooldown_survives_next_run_and_stops_low_success(tier_db, http, code):
    calls = []
    def handler(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/me/adaccounts"):
            return discovery()
        return httpx.Response(http, json={"error": {"code": code}})
    result = exercise(tier_db, handler, count=20)
    assert result["status"] == "LOW_SUCCESS_RATE" and result["total"] == 2 and result["failed"] == 1
    assert tier.cooling(tier_db[0], f"fixture-official-{tier_db[1].uid}", "123")
    before = calls.count("/v26.0/act_123/campaigns")
    exercise(tier_db, handler, count=5)
    assert calls.count("/v26.0/act_123/campaigns") == before


def test_expired_tokens_excluded_and_manual_via_token_not_used(tier_db):
    db, via, staff = tier_db
    save_review_token(db, via.id, "fixture-expired", utcnow() - timedelta(seconds=1)); db.commit()
    via.access_token = "fixture-manual-token"; via.token_status = "ACTIVE"; db.commit()
    assert list(tier.oauth_sources(db)) == []
    with pytest.raises(ValueError):
        tier.start(db, staff.id)


def test_standard_oauth_capture_preserves_review_token(tier_db):
    db, via, _ = tier_db
    original = f"fixture-official-{via.uid}"
    tier.save_oauth_token(db, via.id, "fixture-standard-oauth", utcnow() + timedelta(days=30))
    db.commit()
    assert tier.read(db, f"META_REVIEW_OAUTH_{via.id}")["token"] == original
    assert set(tier.oauth_tokens(db, via.id)) == {original, "fixture-standard-oauth"}


def test_stop_interrupts_delay_before_next_request(tier_db):
    db, _, staff = tier_db
    def sleep(_):
        tier.stop(db)
    result = exercise(tier_db, lambda req: discovery(), count=520, sleep=sleep)
    assert result["status"] == "STOPPED" and result["total"] == 1


def test_single_flight(tier_db):
    db, _, staff = tier_db
    tier.start(db, staff.id)
    with pytest.raises(ValueError):
        tier.start(db, staff.id)


def test_cooldown_expires_and_does_not_follow_replaced_token(tier_db, monkeypatch):
    db, via, _ = tier_db
    token = f"fixture-official-{via.uid}"
    tier.cooldown(db, token, "123", MetaAPIError("fixture", status_code=403, error_code=200))
    assert tier.cooling(db, token, "123")
    assert not tier.cooling(db, token + "-new", "123")
    future = utcnow() + timedelta(hours=25)
    monkeypatch.setattr(tier, "utcnow", lambda: future)
    assert not tier.cooling(db, token, "123")


def test_routes_require_owner_before_running(db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.v1.meta_review import router
    from app.db import get_db
    application = FastAPI(); application.include_router(router)
    application.dependency_overrides[get_db] = lambda: db
    client = TestClient(application)
    assert client.get("/meta-review/access-tier").status_code == 401
    assert client.post("/meta-review/access-tier/start", json={}).status_code == 401
    assert client.post("/meta-review/access-tier/stop", json={}).status_code == 401


def test_one_billing_field_400_preserves_other_optional_values():
    def handler(req):
        fields = req.url.params["fields"]
        if "funding_source_details" in fields:
            return httpx.Response(400, json={"error": {"code": 100}})
        if "adspaymentcycle" in fields:
            return httpx.Response(200, json={"adspaymentcycle": {"data": [{"threshold_amount": "500000"}]}})
        if "insights" in fields:
            alias = "insights_yesterday" if "yesterday" in fields else "insights_month" if "this_month" in fields else "insights"
            return httpx.Response(200, json={alias: {"data": [{"spend": "100000"}]}})
        return httpx.Response(200, json={"id": "act_123", "currency": "VND", "account_status": 1, "balance": "250000", "amount_spent": "100000"})
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(handler)) as connector:
        result = connector.get_ad_account_billing_health("act_123")
    assert result["balance_str"] == "250000" and result["billing_threshold"] == 500000
    assert result["spend_today_str"] == "100000" and result["card_display"] is None
    assert result["unavailable_fields"] == ["funding_source_details"]


def test_telegram_only_formats_display_not_callback_ids():
    bot = TelegramBotConnector(use_mock=True)
    markup = {"inline_keyboard": [[{"text": "TKQC", "callback_data": "act_123"}]]}
    bot.send_message("1", "TKQC <code>act_123</code>", reply_markup=markup)
    assert bot.sent_messages[0]["text"] == "TKQC <code>123</code>"
    assert bot.sent_messages[0]["reply_markup"] == markup
