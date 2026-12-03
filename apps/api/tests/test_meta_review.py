"""The review flow exercises real v26 request shapes with a fake transport."""

from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.meta_review import review_http_client, router
from app.connectors.meta import MetaAPIError
from app.connectors.meta_review import MetaReviewConnector, graph_money
from app.core.config import settings
from app.core.security import require_owner
from app.db import get_db
from app.models.app_setting import AppSetting
from app.models.customer import utcnow
from app.models.staff import StaffAuditLog, StaffUser
from app.models.via import ViaProfile
from app.services.meta_review import record_call, review_health, review_token, save_review_token

FIXTURE_TOKEN = "fixture-graph-user"
FIXTURE_PAGE_TOKEN = "fixture-graph-page"


@pytest.mark.parametrize(("operation", "expected"), [
    ("accounts", "me/adaccounts"), ("campaigns", "act_123/campaigns"), ("adsets", "act_123/adsets"),
    ("insights", "act_123/insights"), ("businesses", "me/businesses"), ("owned-accounts", "123/owned_ad_accounts"),
    ("members", "123/business_users"), ("catalogs", "123/owned_product_catalogs"),
    ("products", "123/products"), ("pages", "me/accounts"),
])
def test_versioned_list_operations(operation, expected, monkeypatch):
    monkeypatch.setattr(settings, "facebook_app_secret", "fixture-secret")
    recorded = []

    def handle(req):
        assert req.url.host == "graph.facebook.com"
        assert req.url.path == f"/v26.0/{expected}"
        assert req.headers["Authorization"] == f"Bearer {FIXTURE_TOKEN}"
        assert req.url.params["after"] == "first"
        assert req.url.params.get("date_preset") == ("yesterday" if operation == "insights" else None)
        assert "appsecret_proof" in req.url.params
        assert "access_token" not in req.url.params
        return httpx.Response(200, json={"data": [{"id": "42"}],
            "paging": {"next": "https://example.invalid/?access_token=dont-return", "cursors": {"after": "abc"}}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        graph = MetaReviewConnector(FIXTURE_TOKEN, client, lambda *args: recorded.append(args))
        assert graph.list(operation, "123", after="first") == {"items": [{"id": "42"}], "next": "abc"}
    assert recorded == [(operation, True, 200, None)]


def test_posts_use_page_token_and_summary_only():
    def handle(req):
        if req.url.path == "/v26.0/123":
            assert req.headers["Authorization"] == f"Bearer {FIXTURE_TOKEN}"
            assert req.url.params["fields"] == "id,access_token"
            return httpx.Response(200, json={"id": "123", "access_token": FIXTURE_PAGE_TOKEN})
        assert req.url.path == "/v26.0/123/posts"
        assert req.headers["Authorization"] == f"Bearer {FIXTURE_PAGE_TOKEN}"
        assert "comments.limit(0).summary(true)" in req.url.params["fields"]
        return httpx.Response(200, json={"data": [{"id": "123_456", "comments": {"summary": {"total_count": 2}}}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        result = MetaReviewConnector(FIXTURE_TOKEN, client, lambda *_: None).list("posts", "123")
    assert FIXTURE_PAGE_TOKEN not in str(result)
    assert result["items"][0]["comments"]["summary"]["total_count"] == 2


@pytest.mark.parametrize(("status", "body", "expected_code"), [
    (403, {"error": {"code": 200, "message": "sensitive fixture"}}, 200),
    (200, {"error": {"code": 190}}, 190), (200, {"data": {}}, None), (302, {}, None),
])
def test_failure_counted_once_and_error_details_minimized(status, body, expected_code):
    recorded = []
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))) as client:
        graph = MetaReviewConnector(FIXTURE_TOKEN, client, lambda *args: recorded.append(args))
        with pytest.raises(MetaAPIError) as failed:
            graph.list("accounts")
    assert "sensitive fixture" not in str(failed.value)
    assert recorded == [("accounts", False, status, expected_code)]


def test_graph_money_uses_currency_and_endpoint_units():
    assert graph_money(Decimal("1234.5"), "VND", minor_units=True) == "1235"
    assert graph_money(Decimal("12.345"), "USD", minor_units=True) == "1235"
    assert graph_money(Decimal("12.345"), "USD", minor_units=False) == "12.35"
    assert graph_money(Decimal("0"), "USD", minor_units=False) == "0.00"
    with pytest.raises(ValueError):
        graph_money(Decimal("12"), "AUD", minor_units=True)


@pytest.fixture()
def review_db(db, monkeypatch):
    monkeypatch.setattr(settings, "facebook_app_id", "912345")
    monkeypatch.setattr(settings, "facebook_app_secret", "fixture-secret")
    staff = StaffUser(username="review-owner-fixture", full_name="Review Owner", email="review@example.test",
                      password_hash="placeholder", role="OWNER", is_active=True)
    via = ViaProfile(uid="912222222222", profile_name="Review Fixture", profile_dir="fixture", user_agent="test", encrypted_credentials="")
    db.add_all([staff, via])
    db.flush()
    save_review_token(db, via.id, FIXTURE_TOKEN, utcnow() + timedelta(days=60))
    db.commit()
    yield db, staff, via
    db.query(StaffAuditLog).filter(StaffAuditLog.staff_id == staff.id).delete()
    db.query(AppSetting).filter(AppSetting.key == f"META_REVIEW_OAUTH_{via.id}").delete()
    db.delete(via)
    db.delete(staff)
    db.commit()


def test_health_persists_counts_separates_marketing_and_uses_unrounded_threshold(review_db):
    db, staff, via = review_db
    assert review_token(db, via.id) == FIXTURE_TOKEN
    assert FIXTURE_TOKEN not in db.get(AppSetting, f"META_REVIEW_OAUTH_{via.id}").encrypted_value
    assert review_health(db)["success_rate"] is None
    record_call(db, staff, "profile", True, 200, None)
    record_call(db, staff, "insights", False, 403, 200)
    rows = [StaffAuditLog(staff_id=staff.id, action_type="META_REVIEW_MARKETING_CALL", recipient_info="meta_app:912345",
                          status="SUCCESS" if i < 425 else "FAILED") for i in range(499)]
    db.add_all(rows)
    db.commit()
    health = review_health(db)
    assert health["total"] == 501
    assert health["successful"] == 426
    assert health["marketing"]["recent"] == {"total": 500, "successful": 425, "success_rate": "85.00"}
    assert health["marketing"]["target_met"] is True
    record_call(db, staff, "campaigns", True, 200, None)
    assert review_health(db)["marketing"]["target_met"] is True
    record_call(db, staff, "campaigns", False, 429, 4)
    health = review_health(db)
    assert health["last_error"]["meta_code"] == 4
    assert health["marketing"]["target_met"] is True
    record_call(db, staff, "campaigns", False, 429, 4)
    assert review_health(db)["marketing"]["target_met"] is False


def test_health_uses_fifteen_days_for_volume_and_latest_calls_for_rate(review_db):
    db, staff, _ = review_db
    db.add(StaffAuditLog(staff_id=staff.id, action_type="META_REVIEW_MARKETING_CALL", recipient_info="meta_app:912345",
                        status="SUCCESS", created_at=utcnow() - timedelta(days=16)))
    db.commit()
    health = review_health(db)
    assert health["window_days"] == 15 and health["marketing"]["total"] == 0
    assert health["marketing"]["recent"]["total"] == 0


@pytest.fixture()
def review_api(review_db, monkeypatch):
    db, staff, via = review_db
    calls = []
    account = {"id": "act_123", "account_id": "123", "account_status": 1, "currency": "USD", "user_tasks": ["MANAGE"]}

    def handle(req):
        calls.append(req)
        if req.url.path == "/v26.0/act_123" and req.method == "GET":
            return httpx.Response(200, json=account)
        if req.url.path == "/v26.0/321" and req.method == "GET":
            return httpx.Response(200, json={"id": "321", "account_id": "123"})
        if req.url.path == "/v26.0/act_123/campaigns" and req.method == "POST":
            return httpx.Response(200, json={"id": "321"})
        if req.url.path == "/v26.0/456":
            return httpx.Response(200, json={"id": "456", "instagram_business_account": {"id": "99", "username": "fixture"}})
        if req.url.path == "/v26.0/me":
            return httpx.Response(200, json={"id": "42", "name": "Review Fixture", "email": "review@example.test"})
        if req.method == "GET":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"success": True})

    def get_client():
        with httpx.Client(transport=httpx.MockTransport(handle)) as client:
            yield client

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides.update({get_db: lambda: db, require_owner: lambda: staff, review_http_client: get_client})
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "meta_writes_enabled", True)
    with TestClient(app) as client:
        yield app, client, f"?via_id={via.id}", account, calls


def test_account_gate_skips_insights_for_disabled_or_unverified(review_api):
    _, client, query, account, calls = review_api
    for status, tasks in [(2, ["MANAGE"]), (1, [])]:
        account.update(account_status=status, user_tasks=tasks)
        response = client.get(f"/meta-review/accounts/123/insights{query}")
        assert response.status_code == 409
    assert [r.url.path for r in calls] == ["/v26.0/act_123"] * 2
    assert client.get("/meta-review/health").json()["marketing"]["total"] == 2


def test_read_profile_instagram_and_insights(review_api):
    _, client, query, _, calls = review_api
    assert client.get(f"/meta-review/profile{query}").json()["email"] == "review@example.test"
    assert calls[-1].url.params["fields"] == "id,name,email,picture"
    assert client.get(f"/meta-review/pages/456/instagram{query}").json()["account"]["username"] == "fixture"
    assert "instagram_business_account{id,username,name,followers_count}" in calls[-1].url.params["fields"]
    assert client.get(f"/meta-review/accounts/123/insights{query}").json()["items"] == []
    assert calls[-1].url.params["date_preset"] == "yesterday"


def test_writes_require_confirmation_guard_and_account_permission(review_api, monkeypatch):
    _, client, query, account, calls = review_api
    path = f"/meta-review/accounts/123{query}"
    assert client.post(path, json={"name": "fixture"}).status_code == 422
    monkeypatch.setattr(settings, "app_env", "staging")
    assert client.post(path, json={"confirm": True, "name": "fixture"}).status_code == 403
    assert calls == []
    monkeypatch.setattr(settings, "app_env", "production")
    account["user_tasks"] = ["ANALYZE"]
    assert client.post(path, json={"confirm": True, "name": "fixture"}).status_code == 409
    assert len(calls) == 1 and calls[0].method == "GET"


def test_health_reports_allowlist_without_exposing_ids_and_guard_applies(review_api, monkeypatch):
    _, client, query, _, calls = review_api
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "123456789,act_123456789,456")
    health = client.get("/meta-review/health").json()
    assert health["writes_enabled"] is True
    assert health["allowlist_enabled"] is True and health["allowlist_count"] == 2
    assert client.post(f"/meta-review/accounts/123{query}", json={"spend_cap": "1", "confirm": True}).status_code == 403
    assert not calls


def test_confirmed_money_writes_and_user_tasks(review_api):
    _, client, query, _, calls = review_api
    root = "/meta-review/accounts/123"
    assert client.post(f"{root}/campaigns{query}", json={"confirm": True, "name": "Review Fixture",
        "daily_budget": "10.555", "objective": "OUTCOME_TRAFFIC", "special_ad_categories": []}).json() == {"id": "321"}
    values = parse_qs(calls[-1].content.decode())
    assert values["status"] == ["PAUSED"]
    assert values["daily_budget"] == ["1056"]
    assert values["special_ad_categories"] == ["[]"]
    assert client.post(f"{root}/campaigns/321{query}", json={"confirm": True, "status": "ACTIVE", "daily_budget": "11"}).status_code == 200
    assert parse_qs(calls[-1].content.decode())["daily_budget"] == ["1100"]
    assert client.post(f"{root}{query}", json={"confirm": True, "name": "Review account", "spend_cap": "12.345"}).status_code == 200
    assert parse_qs(calls[-1].content.decode())["spend_cap"] == ["12.35"]
    assert client.post(f"{root}/assigned-users{query}", json={"confirm": True, "user_id": "777", "tasks": ["ANALYZE"]}).status_code == 200
    assert parse_qs(calls[-1].content.decode())["tasks"] == ['["ANALYZE"]']
    assert client.delete(f"{root}/assigned-users/777{query}&confirm=true").status_code == 200
    assert calls[-1].method == "DELETE" and calls[-1].url.params["user"] == "777"


def test_non_owner_cannot_access_review(review_api):
    app, client, query, _, calls = review_api
    del app.dependency_overrides[require_owner]
    assert client.get(f"/meta-review/profile{query}").status_code == 401
    assert calls == []
