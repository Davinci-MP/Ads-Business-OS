"""No real HTTP: write policy covers legacy caps, object writes and mixed batches."""
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.v1.ads_check import adscheck_router, bridge_adscheck_router
from app.connectors.meta import MetaAPIError, MetaAdsConnector, MetaWriteDenied
from app.core.config import Settings, settings
from app.core.local_admin import require_adscheck_read_access, require_bridge_token
from app.core.meta_write import writes_enabled, require_meta_write
from app.db import get_db
from app.models.via import SyncedAdAccount, ViaProfile


@pytest.fixture
def write_policy(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "meta_writes_enabled", True)
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "")


def test_allowlist_env_normalizes_and_rejects_invalid_ids(monkeypatch):
    monkeypatch.setenv("ADSOS_META_WRITE_ALLOWLIST_IDS", " act_123456789 , 456 ,123456789 ")
    config = Settings(_env_file=None)
    assert config.meta_write_allowlist == {"123456789", "456"}
    for bad in ("garbage", "act_", ",,", "123,invalid", "１２３"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, meta_write_allowlist_ids=bad)


def test_policy_uses_or_for_account_and_target_bm_and_requires_target(write_policy, monkeypatch):
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "act_123456789,456")
    assert writes_enabled([" act_123456789 "])
    assert writes_enabled(["999", "456"])
    assert writes_enabled()  # health reports the global switch separately from scope
    with pytest.raises(PermissionError):
        require_meta_write([])
    with pytest.raises(PermissionError):
        require_meta_write(["999"])


@pytest.mark.parametrize("mock", [False, True])
@pytest.mark.parametrize("env,enabled", [("production", False), ("staging", True), ("staging", False), ("unknown", True)])
def test_cap_connector_blocks_before_http(write_policy, monkeypatch, env, enabled, mock):
    monkeypatch.setattr(settings, "app_env", env)
    monkeypatch.setattr(settings, "meta_writes_enabled", enabled)
    calls = []
    with MetaAdsConnector(access_token="fixture", use_mock=mock, transport=httpx.MockTransport(lambda r: calls.append(r))) as graph:
        with pytest.raises(MetaWriteDenied) as denied:
            graph.update_ad_account_spend_cap("123456789", Decimal("100"), "VND")
    assert denied.value.status_code == 403 and not calls


@pytest.mark.parametrize("allowed,account,ok", [("123456789", "123456789", True),
    ("123456789", "act_123456789", True), ("123456789", "999", False), ("", "999", True)])
def test_cap_allowlist_and_empty_compatibility(write_policy, monkeypatch, allowed, account, ok):
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", allowed)
    calls = []
    def transport(request):
        calls.append(request)
        return httpx.Response(200, json={"success": True})
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(transport)) as graph:
        if ok:
            assert graph.update_ad_account_spend_cap(account, Decimal("100"), "VND")["mode"] == "live"
        else:
            with pytest.raises(MetaWriteDenied) as denied:
                graph.update_ad_account_spend_cap(account, Decimal("100"), "VND")
            assert denied.value.status_code == 403
    assert len(calls) == int(ok)
    if ok:
        assert b"spend_cap=100" in calls[0].content  # VND offset remains 1


def test_cap_does_not_report_success_for_unconfirmed_meta_response(write_policy):
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"success": False}))) as graph:
        with pytest.raises(MetaAPIError, match="chưa xác nhận"):
            graph.update_ad_account_spend_cap("123456789", Decimal("100"), "VND")


@pytest.fixture
def cap_api(db, monkeypatch, write_policy):
    via = ViaProfile(uid=uuid4().hex, profile_name="Guard fixture", profile_dir="fixture", user_agent="test", encrypted_credentials="")
    db.add(via); db.flush()
    account = SyncedAdAccount(act_id="123456789", name="Guard", via_profile_id=via.id, currency="VND")
    db.add(account); db.commit()
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"success": True})
    graph = MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(handler))
    get_mock_client = graph._get_client
    monkeypatch.setattr(MetaAdsConnector, "_get_client", lambda self: get_mock_client())
    monkeypatch.setattr("app.services.meta_tokens.build_job_connector", lambda db: graph)
    application = FastAPI()
    application.include_router(adscheck_router, prefix="/api/v1")
    application.include_router(bridge_adscheck_router, prefix="/api/v1")
    application.dependency_overrides.update({get_db: lambda: db,
        require_adscheck_read_access: lambda: None, require_bridge_token: lambda: None})
    yield TestClient(application), calls, account
    graph.close(); db.delete(account); db.delete(via); db.commit()


@pytest.mark.parametrize("bridge", [False, True])
@pytest.mark.parametrize("mode", ["api", "token"])
@pytest.mark.parametrize("env,enabled,allowed,status", [("production", False, "", 403),
    ("staging", True, "", 403), ("production", True, "999", 403),
    ("production", True, "123456789", 200), ("production", True, "", 200)])
def test_spend_cap_routes_guard(cap_api, monkeypatch, bridge, mode, env, enabled, allowed, status):
    client, calls, account = cap_api
    monkeypatch.setattr(settings, "app_env", env)
    monkeypatch.setattr(settings, "meta_writes_enabled", enabled)
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", allowed)
    body = {"spend_cap": "100", "source_mode": mode, "access_token": "fixture"}
    path = "/api/v1/adscheck/accounts/123456789/spend-cap"
    if bridge:
        path = "/api/v1/adscheck/bridge-spend-cap"
        body |= {"act_id": "act_123456789", "update_on_meta": True}
    response = client.post(path, json=body)
    assert response.status_code == status, response.text
    assert len(calls) == int(status == 200)
    if status == 403:
        assert account.spend_cap is None


def test_bridge_checks_scope_before_looking_up_unknown_account(cap_api, monkeypatch):
    client, calls, _ = cap_api
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "123456789")
    result = client.post("/api/v1/adscheck/bridge-spend-cap", json={"act_id": "999", "spend_cap": "100", "update_on_meta": True})
    assert result.status_code == 403 and not calls


def test_mixed_batch_is_rejected_before_any_post(write_policy, monkeypatch):
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "123456789")
    calls = []
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(lambda r: calls.append(r))) as graph:
        with pytest.raises(MetaWriteDenied):
            graph.batch_request([{"method": "POST", "relative_url": "act_123456789", "body": "name=ok"},
                                 {"method": "DELETE", "relative_url": "act_999/assigned_users?user=1"}])
    assert not calls


@pytest.mark.parametrize("path,body", [("act_123456789/../act_999", "name=bad"),
    ("act_123456789/%2e%2e/act_999", "name=bad"),
    ("act_999/agencies?business=999", "business=123456789"),
    ("act_999/agencies", "business=999&business=123456789")])
def test_batch_cannot_hide_destination_in_path_or_duplicate_parameters(write_policy, monkeypatch, path, body):
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "123456789")
    calls = []
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(lambda r: calls.append(r))) as graph:
        with pytest.raises(MetaWriteDenied):
            graph.batch_request([{"method": "POST", "relative_url": path, "body": body}])
    assert not calls


def test_child_object_write_checks_real_account_not_object_id(write_policy, monkeypatch):
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "123456789")
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"id": "321", "account_id": "999"})
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(handler)) as graph:
        with pytest.raises(MetaWriteDenied):
            graph.update_campaign_status("321", "PAUSED")
    assert [r.method for r in calls] == ["GET"]


def test_read_only_batch_is_available_with_writes_disabled(write_policy, monkeypatch):
    monkeypatch.setattr(settings, "meta_writes_enabled", False)
    with MetaAdsConnector(use_mock=True) as graph:
        assert graph.batch_request([{"method": "GET", "relative_url": "act_mock_1"}])


def test_allowed_graph_post_and_child_write_keep_working(write_policy, monkeypatch):
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "123456789")
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"id": "321", "account_id": "123456789"} if request.method == "GET" else {"success": True})
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(handler)) as graph:
        graph._graph_post("act_123456789/campaigns", {"name": "Fixture", "status": "PAUSED"}, "fixture")
        graph.update_campaign_status("321", "PAUSED")
    assert [r.method for r in calls] == ["POST", "GET", "POST"]


def test_batch_partner_target_bm_is_allowed(write_policy, monkeypatch):
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "456")
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=[{"code": 200, "body": '{"success":true}'}])
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(handler)) as graph:
        result = graph.batch_request([{"method": "POST", "relative_url": "act_999/agencies", "body": "business=456&permitted_tasks=ANALYZE"}])
    assert len(result) == 1 and len(calls) == 1 and calls[0].method == "POST"


def test_seeding_posts_obey_environment_and_cannot_bypass_bm_account_allowlist(write_policy, monkeypatch):
    from app.services.maxcare_seeding import _graph_post, _writes_enabled
    monkeypatch.setattr(settings, "app_env", "staging")
    assert _writes_enabled() is False
    with pytest.raises(MetaWriteDenied):
        _graph_post("fixture", "123/likes", {})
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "123")
    with pytest.raises(MetaWriteDenied):
        _graph_post("fixture", "123/likes", {})
