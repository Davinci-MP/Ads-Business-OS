"""Official request contracts and persistent campaign draft publication."""
import json
from uuid import uuid4
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.official_marketing import router, connector, operator
from app.connectors.meta_review import MetaReviewConnector
from app.connectors.meta import MetaAPIError
from app.core.config import settings
from app.db import get_db
from app.models.staff import StaffUser, StaffAuditLog
from app.models.extension_remote import SavedAdAsset


@pytest.fixture
def official(db, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "meta_writes_enabled", True)
    staff = StaffUser(username=f"official-{uuid4().hex[:10]}", full_name="Fixture", password_hash="fixture", role="OWNER", is_active=True)
    db.add(staff); db.commit()
    requests = []
    def transport(request):
        fields = parse_qs(request.content.decode()) if request.method == "POST" else dict(request.url.params)
        requests.append((request.method, request.url.path, fields))
        path = request.url.path
        if path.endswith("/act_123") and request.method == "GET":
            return httpx.Response(200, json={"id": "act_123", "account_status": 1, "currency": "USD", "user_tasks": ["MANAGE"], "business": {"id": "456"}})
        if path.endswith("/business_users"):
            return httpx.Response(200, json={"data": [{"id": "789", "name": "Operator", "role": "EMPLOYEE"}]})
        if path.endswith("/saved_audiences"):
            return httpx.Response(200, json={"data": [{"id": "321", "name": "VN", "targeting": {"geo_locations": {"countries": ["VN"]}}}]})
        if path.endswith("/campaigns") or path.endswith("/adsets"):
            return httpx.Response(200, json={"id": "999"})
        return httpx.Response(200, json={"success": True})
    graph = MetaReviewConnector("fixture", httpx.Client(transport=httpx.MockTransport(transport)), lambda *args: None)
    application = FastAPI(); application.include_router(router, prefix="/api/v1")
    application.dependency_overrides[get_db] = lambda: db
    application.dependency_overrides[operator] = lambda: staff
    application.dependency_overrides[connector] = lambda: graph
    yield TestClient(application), requests, db, graph
    graph.client.close()
    db.query(SavedAdAsset).filter(SavedAdAsset.source_account_id == "123", SavedAdAsset.asset_type.in_(["OFFICIAL_CAMPAIGN_DRAFT", "OFFICIAL_AUDIENCE"])).delete(synchronize_session=False)
    db.query(StaffAuditLog).filter(StaffAuditLog.staff_id == staff.id).delete(synchronize_session=False)
    db.delete(staff); db.commit()


def test_share_partner_uses_permitted_tasks(official):
    client, calls, _, _ = official
    result = client.post("/api/v1/adscheck/accounts/share-bm", json={"account_id": "123", "bm_id": "456", "tasks": ["MANAGE"], "confirm": True})
    assert result.status_code == 200, result.text
    assert calls[-1][1] == "/v26.0/act_123/agencies"
    assert calls[-1][2]["business"] == ["456"]
    assert json.loads(calls[-1][2]["permitted_tasks"][0]) == ["MANAGE"]


def test_assignment_checks_membership_and_business(official):
    client, calls, _, _ = official
    body = {"account_id": "123", "bm_id": "456", "user_id": "789", "tasks": ["ADVERTISE"], "confirm": True}
    assert client.post("/api/v1/adscheck/accounts/assign-bm-user", json=body).status_code == 200
    assert calls[-1][1].endswith("/assigned_users")
    assert calls[-1][2]["user"] == ["789"]
    before = len([c for c in calls if c[0] == "POST"])
    body["user_id"] = "111"
    assert client.post("/api/v1/adscheck/accounts/assign-bm-user", json=body).status_code == 409
    body["bm_id"] = "222"
    assert client.post("/api/v1/adscheck/accounts/assign-bm-user", json=body).status_code == 409
    assert len([c for c in calls if c[0] == "POST"]) == before


def test_saved_audience_is_read_only_and_crm_template_is_explicit(official):
    client, calls, _, _ = official
    base = "/api/v1/adscheck/accounts/123"
    assert client.get(base + "/saved-audiences").json()["items"][0]["id"] == "321"
    assert client.post(base + "/saved-audiences", json={}).status_code == 405
    result = client.post(base + "/audience-templates", json={"name": "CRM VN", "targeting": {"geo_locations": {"countries": ["VN"]}}})
    assert result.status_code == 200
    assert not any(c[0] == "POST" for c in calls)


def draft_body():
    return {"campaign": {"name": "Campaign test", "objective": "OUTCOME_TRAFFIC", "daily_budget": "12.34", "special_ad_categories": [], "confirm": True},
            "draft": {"accountId": "act_123"}, "adsets": [{"name": "VN", "optimization_goal": "LINK_CLICKS", "billing_event": "IMPRESSIONS", "targeting": {"geo_locations": {"countries": ["VN"]}}}]}


def test_draft_persists_and_publishes_paused_once_with_targeting(official):
    client, calls, db, _ = official
    base = "/api/v1/adscheck/accounts/123"
    draft = client.post(base + "/drafts", json=draft_body()).json()
    result = client.post(f"{base}/drafts/{draft['id']}/publish", json={"confirm": True})
    assert result.status_code == 200, result.text
    assert db.get(SavedAdAsset, draft["id"]).payload["status"] == "PAUSED"
    campaign = next(c[2] for c in calls if c[1].endswith("/campaigns"))
    assert campaign["status"] == ["PAUSED"] and campaign["daily_budget"] == ["1234"]
    adset = next(c[2] for c in calls if c[1].endswith("/adsets"))
    assert adset["status"] == ["PAUSED"]
    assert json.loads(adset["targeting"][0])["geo_locations"]["countries"] == ["VN"]
    count = len(calls)
    assert client.post(f"{base}/drafts/{draft['id']}/publish", json={"confirm": True}).status_code == 409
    assert client.post(f"/api/v1/adscheck/accounts/222/drafts/{draft['id']}/publish", json={"confirm": True}).status_code == 404
    assert len(calls) == count


def test_read_only_environment_blocks_mutations(official, monkeypatch):
    client, calls, _, _ = official
    monkeypatch.setattr(settings, "app_env", "staging")
    result = client.post("/api/v1/adscheck/accounts/share-bm", json={"account_id": "123", "bm_id": "456", "tasks": ["ANALYZE"], "confirm": True})
    assert result.status_code == 403
    assert not calls


@pytest.mark.parametrize("allowed,status", [("123", 200), ("act_123", 200), ("999", 403), ("", 200)])
def test_official_allowlist_guards_settings_and_publish(official, monkeypatch, allowed, status):
    client, calls, _, _ = official
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", allowed)
    base = "/api/v1/adscheck/accounts/123"
    assert client.post(base + "/settings", json={"spend_cap": "100", "confirm": True}).status_code == status
    draft = client.post(base + "/drafts", json=draft_body()).json()
    assert client.post(f"{base}/drafts/{draft['id']}/publish", json={"confirm": True}).status_code == status
    if status == 403:
        assert not calls


@pytest.mark.parametrize("allowed,status", [("123", 200), ("888", 200), ("456", 403), ("789", 403), ("", 200)])
def test_partner_allowlist_uses_destination_bm_not_source_or_user(official, monkeypatch, allowed, status):
    client, calls, _, _ = official
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", allowed)
    response = client.post("/api/v1/adscheck/accounts/share-bm", json={"account_id": "123", "bm_id": "888", "tasks": ["ANALYZE"], "confirm": True})
    assert response.status_code == status
    if status == 403:
        assert not calls


@pytest.mark.parametrize("allowed,status", [("123", 200), ("456", 200), ("789", 403)])
def test_assign_allowlist_does_not_treat_user_id_as_business(official, monkeypatch, allowed, status):
    client, calls, _, _ = official
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", allowed)
    response = client.post("/api/v1/adscheck/accounts/assign-bm-user", json={"account_id": "123", "bm_id": "456", "user_id": "789", "tasks": ["ANALYZE"], "confirm": True})
    assert response.status_code == status
    if status == 403:
        assert not calls


def test_ambiguous_meta_failure_keeps_claim_and_blocks_retry(official, monkeypatch):
    client, _, db, graph = official
    base = "/api/v1/adscheck/accounts/123"
    draft = client.post(base + "/drafts", json=draft_body()).json()
    def fail(*args):
        raise MetaAPIError("Fixture network timeout")
    monkeypatch.setattr(graph, "create_campaign", fail)
    with pytest.raises(MetaAPIError):
        client.post(f"{base}/drafts/{draft['id']}/publish", json={"confirm": True})
    assert db.get(SavedAdAsset, draft["id"]).payload["status"] == "PUBLISHING"
    assert client.post(f"{base}/drafts/{draft['id']}/publish", json={"confirm": True}).status_code == 409


def test_new_routes_require_login(db):
    application = FastAPI(); application.include_router(router, prefix="/api/v1")
    application.dependency_overrides[get_db] = lambda: db
    client = TestClient(application)
    assert client.get("/api/v1/adscheck/accounts/123/templates").status_code == 401
    assert client.post("/api/v1/adscheck/accounts/share-bm", json={}).status_code == 401


def test_staging_pilot_reads_and_templates_without_graph_writes(official, monkeypatch):
    client, calls, _, _ = official
    monkeypatch.setattr(settings, "app_env", "staging")
    base = "/api/v1/adscheck/accounts/123"
    assert client.get("/api/v1/adscheck/businesses/456/users").status_code == 200
    assert client.get(base + "/saved-audiences").status_code == 200
    draft = client.post(base + "/drafts", json=draft_body()).json()
    assert client.get(base + "/templates").status_code == 200
    assert client.post(f"{base}/drafts/{draft['id']}/publish", json={"confirm": True}).status_code == 403
    assert not any(method == "POST" for method, _, _ in calls)
