"""Mock Official Graph contracts and CRM invitation state transitions."""
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1.bm_shares import router
from app.core.security import get_current_staff as operator
from app.connectors.meta_bm_share import MetaBmShareConnector
from app.connectors.meta_review import MetaReviewConnector
from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.db import get_db
from app.models import AdAccount, AdAccountAssignment, Customer, SyncedAdAccount, TelegramOutbox, ViaProfile
from app.models.bm_share import BmShareRequest
from app.models.customer import utcnow
from app.models.staff import StaffUser, StaffAuditLog
from app.services import bm_shares as service
from app.services.app_settings import set_customer_fee_for_month

REAL_SHARE_CONNECTOR = service.share_connector


@pytest.fixture
def flow(db, monkeypatch, request):
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "meta_writes_enabled", True)
    tag = uuid4().hex[:10]
    customer = Customer(name=f"Share-{tag}", telegram_chat_id=str(uuid4().int)[:14], telegram_username=f"share_{tag}", fee_rate=Decimal("0.04"))
    other = Customer(name=f"Other-{tag}")
    staff = StaffUser(username=f"share_{tag}", full_name="Fixture", password_hash="fixture", role="OWNER", is_active=True)
    via = ViaProfile(uid=f"share-{tag}", profile_name="Fixture", profile_dir="fixture", user_agent="test", encrypted_credentials="")
    db.add_all([customer, other, staff, via]); db.flush()
    act = getattr(request, "param", None) or str(uuid4().int)[:15]
    synced = SyncedAdAccount(act_id=act, name="Share account", via_profile_id=via.id, account_status=1, status_dot="LIVE", bm_id="456")
    db.add(synced); db.commit()
    state = {"member": True, "pending": False, "invite_count": 0, "denied": False, "revoke_denied": False}
    calls = []
    email = f"{tag}@example.test"

    def handler(req):
        from urllib.parse import parse_qs
        body = parse_qs(req.content.decode()) if req.method == "POST" else dict(req.url.params)
        calls.append((req.method, req.url.path, body))
        assert req.url.path.startswith("/v26.0/")
        if state.get("deny_edge") and req.url.path.endswith("/" + state["deny_edge"]):
            return httpx.Response(403, json={"error": {"code": 200, "message": "Requires business permission"}})
        if state["denied"] or (req.method == "DELETE" and state["revoke_denied"]):
            return httpx.Response(403, json={"error": {"code": 200, "message": "fixture"}})
        if req.url.path.endswith(f"/act_{act}"):
            info = {"id": f"act_{act}", "account_status": state.get("account_status", 1), "business": {"id": state.get("meta_owner", "456")}}
            if not state.get("omit_tasks"):
                info["user_tasks"] = ["MANAGE"]
            return httpx.Response(200, json=info)
        if req.url.path.endswith("/owned_ad_accounts"):
            return httpx.Response(200, json={"data": []})
        if req.url.path.endswith("/client_ad_accounts"):
            return httpx.Response(200, json={"data": [{"id": f"act_{act}"}]})
        if req.url.path.endswith("/business_users"):
            if req.method == "POST":
                assert body["role"] == ["EMPLOYEE"]
                assert body["email"][0] in state.get("emails", [email])
                state["invite_count"] += 1; state["pending"] = True
                if "pending_emails" in state:
                    state["pending_emails"].add(body["email"][0])
                return httpx.Response(200, json={"id": "999"})
            return httpx.Response(200, json={"data": state.get("members", [{"id": "789", "email": email.upper(), "role": "EMPLOYEE"}] if state["member"] else [])})
        if req.url.path.endswith("/pending_users"):
            queried_email = req.url.params["email"]
            assert queried_email in state.get("emails", [email])
            pending = queried_email in state["pending_emails"] if "pending_emails" in state else state["pending"]
            return httpx.Response(200, json={"data": [{"id": "999", "email": queried_email, "invite_link": "https://business.facebook.com/invitation/?id=fixture"}] if pending else []})
        return httpx.Response(200, json={"success": True})

    @contextmanager
    def connector(*args, **kwargs):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            yield MetaBmShareConnector(MetaReviewConnector("fixture-token", client, lambda *args: None))
    monkeypatch.setattr(service, "share_connector", connector)
    notifier = TelegramBotConnector(use_mock=True)
    monkeypatch.setattr("app.services.telegram_bot.get_configured_telegram_connector", lambda db: notifier)
    application = FastAPI(); application.include_router(router, prefix="/api/v1")
    application.dependency_overrides[get_db] = lambda: db
    application.dependency_overrides[operator] = lambda: staff
    client = TestClient(application)
    base = "/api/v1/ad-accounts/share-bm"
    body = {"customer_id": customer.id, "ad_account_id": act, "business_id": "456", "share_mode": "email", "target_value": email}
    yield {"db": db, "client": client, "base": base, "body": body, "state": state, "calls": calls,
           "customer": customer, "other": other, "synced": synced, "connector": connector, "notifier": notifier,
           "via": via, "staff": staff}
    rows = db.scalars(select(BmShareRequest).where(BmShareRequest.customer_id.in_([customer.id, other.id]))).all()
    outbox_ids = [i for r in rows for i in (r.pending_outbox_id, r.assigned_outbox_id) if i]
    account_ids = [r.ad_account_id for r in rows]
    db.query(BmShareRequest).filter(BmShareRequest.customer_id.in_([customer.id, other.id])).delete(synchronize_session=False)
    db.query(AdAccountAssignment).filter(AdAccountAssignment.ad_account_id.in_(account_ids)).delete(synchronize_session=False)
    db.query(AdAccount).filter(AdAccount.id.in_(account_ids)).delete(synchronize_session=False)
    db.query(TelegramOutbox).filter(TelegramOutbox.id.in_(outbox_ids)).delete(synchronize_session=False)
    db.query(StaffAuditLog).filter(StaffAuditLog.staff_id == staff.id).delete(synchronize_session=False)
    db.delete(synced); db.delete(customer); db.delete(other); db.delete(via); db.delete(staff); db.commit()


def create(f, **changes):
    response = f["client"].post(f["base"], json={**f["body"], **changes})
    assert response.status_code == 200, response.text
    return response.json()


def test_staff_can_share_scoped_account_and_revoke_without_admin_access(flow):
    f = flow
    f["staff"].role = "STAFF_OPS"
    f["staff"].assigned_customer_ids = [f["customer"].id]
    f["staff"].permissions = ["can_share_bm", "can_revoke_bm"]
    f["synced"].customer_id = f["customer"].id
    f["db"].commit()
    row = create(f)
    assert row["status"] == "ASSIGNED"
    assert any(method == "POST" and path.endswith("/assigned_users") for method, path, _ in f["calls"])
    revoked = f["client"].post(f"{f['base']}/{row['id']}/revoke")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "REVOKED"


def test_existing_email_assigned_and_monthly_fee(flow):
    f = flow
    from zoneinfo import ZoneInfo
    set_customer_fee_for_month(f["db"], f["customer"].id, utcnow().astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m"), Decimal("0.05"))
    row = create(f)
    assert row["status"] == "ASSIGNED" and row["business_user_id"] == "789"
    f["db"].refresh(f["synced"])
    assert f["synced"].customer_id == f["customer"].id and f["synced"].service_fee_rate == Decimal("0.0500")
    assert f["state"]["invite_count"] == 0
    assignment = next(c for c in f["calls"] if c[0] == "POST" and c[1].endswith("/assigned_users"))
    assert assignment[2]["business"] == ["456"] and assignment[2]["user"] == ["789"]
    assert len(f["db"].scalars(select(TelegramOutbox).where(TelegramOutbox.chat_id == f["customer"].telegram_chat_id)).all()) == 1
    count = len(f["calls"])
    assert create(f)["id"] != row["id"]
    assert len(f["calls"]) > count
    assert f["db"].get(BmShareRequest, row["id"]).status == "ASSIGNED"


def test_new_email_pending_accept_worker_assigns_once(flow):
    f = flow; f["state"]["member"] = False
    row = create(f)
    assert row["status"] == "PENDING_ACCEPT" and row["invite_link"].startswith("https://business.facebook.com/")
    assert f["synced"].customer_id is None and f["state"]["invite_count"] == 1
    service.run_pending_shares(f["db"], connector_factory=f["connector"])
    assert f["state"]["invite_count"] == 1
    f["state"]["member"] = True
    service.run_pending_shares(f["db"], connector_factory=f["connector"])
    service.run_pending_shares(f["db"], connector_factory=f["connector"])
    history = f["client"].get(f["base"], params={"customer_id": f["customer"].id, "status": "ASSIGNED"}).json()
    assert len(history["items"]) == 1 and history["items"][0]["id"] == row["id"]
    assert sum(c[0] == "POST" and c[1].endswith("/assigned_users") for c in f["calls"]) == 1
    assert len(f["db"].scalars(select(TelegramOutbox).where(TelegramOutbox.chat_id == f["customer"].telegram_chat_id)).all()) == 2


def test_existing_pending_does_not_invite_again(flow):
    f = flow; f["state"].update(member=False, pending=True)
    assert create(f)["status"] == "PENDING_ACCEPT"
    assert f["state"]["invite_count"] == 0


def test_permissions_error_is_persisted_without_assignment(flow):
    f = flow; f["state"]["denied"] = True
    row = create(f)
    assert row["status"] == "FAILED" and row["error_code"] == "200"
    assert "quyền" in row["error_message"]
    assert f["synced"].customer_id is None
    assert f["state"]["invite_count"] == 0


@pytest.mark.parametrize("mode", ["email", "partner_bm"])
def test_revoke_grant_updates_meta_and_closes_only_owned_assignment(flow, mode):
    f = flow
    row = create(f, share_mode=mode, target_value=f["body"]["target_value"] if mode == "email" else "555")
    assert row["status"] == "ASSIGNED"
    response = f["client"].post(f"{f['base']}/{row['id']}/revoke")
    assert response.status_code == 200 and response.json()["status"] == "REVOKED", response.text
    f["db"].refresh(f["synced"])
    assert f["synced"].customer_id is None
    assert any(c[0] == "DELETE" and c[1].endswith("/assigned_users" if mode == "email" else "/agencies") for c in f["calls"])
    assert f["db"].scalar(select(AdAccountAssignment).where(AdAccountAssignment.ad_account_id == f["db"].get(BmShareRequest, row["id"]).ad_account_id)).valid_to is not None


def test_revoke_denied_keeps_crm_assignment(flow):
    f = flow; row = create(f); f["state"]["revoke_denied"] = True
    result = f["client"].post(f"{f['base']}/{row['id']}/revoke").json()
    assert result["status"] == "ASSIGNED" and result["error_code"] == "200"
    assert f["synced"].customer_id == f["customer"].id


def test_revoke_keeps_remote_grant_used_by_another_request(flow, monkeypatch):
    f = flow; row = create(f)
    monkeypatch.setattr(MetaBmShareConnector, "find_email", lambda *args, **kwargs: {"id": "789", "email": "changed@example.test"})
    other = create(f, target_value="changed@example.test")
    # Both accepted emails resolve to the same Business User after an email change.
    assert other["business_user_id"] == row["business_user_id"]
    result = f["client"].post(f"{f['base']}/{row['id']}/revoke").json()
    assert result["status"] == "REVOKED"
    assert not any(c[0] == "DELETE" for c in f["calls"])
    assert f["synced"].customer_id == f["customer"].id


def test_inactive_crm_account_does_not_grant_meta_access(flow):
    f = flow
    account = AdAccount(meta_ad_account_id=f"act_{f['body']['ad_account_id']}", name="Inactive", status="DEAD", timezone_name="Asia/Ho_Chi_Minh")
    f["db"].add(account); f["db"].commit()
    result = f["client"].post(f["base"], json=f["body"])
    assert result.status_code == 409 and not f["calls"]
    f["db"].delete(account); f["db"].commit()


def test_revoke_preserves_preexisting_manual_assignment_and_explicit_fee(flow):
    f = flow
    account = AdAccount(meta_ad_account_id=f"act_{f['body']['ad_account_id']}", name="Manual", status="ACTIVE", timezone_name="Asia/Ho_Chi_Minh")
    f["db"].add(account); f["db"].flush()
    manual = AdAccountAssignment(ad_account_id=account.id, customer_id=f["customer"].id, valid_from=utcnow())
    f["db"].add(manual)
    f["synced"].customer_id = f["customer"].id; f["synced"].service_fee_rate = Decimal("0.07"); f["db"].commit()
    row = create(f)
    assert f["synced"].service_fee_rate == Decimal("0.07")
    result = f["client"].post(f"{f['base']}/{row['id']}/revoke").json()
    assert result["status"] == "REVOKED" and manual.valid_to is None
    assert f["synced"].customer_id == f["customer"].id


def test_request_claim_prevents_concurrent_graph_calls(flow):
    f = flow; f["state"]["member"] = False; row = create(f)
    record = f["db"].get(BmShareRequest, row["id"])
    record.processing_at = utcnow(); f["db"].commit()
    count = len(f["calls"])
    f["client"].post(f"{f['base']}/{row['id']}/verify")
    assert len(f["calls"]) == count


def test_email_lock_prevents_parallel_invitation(flow):
    f = flow; f["state"]["member"] = False
    lock = service._email_lock(f["db"], "456", f["body"]["target_value"])
    assert lock
    row = create(f)
    assert row["status"] == "PENDING_ACCEPT" and f["state"]["invite_count"] == 0


def test_ambiguous_invitation_does_not_resend(flow, monkeypatch):
    from app.connectors.meta import MetaAPIError
    f = flow; f["state"]["member"] = False
    def fail(*args):
        raise MetaAPIError("fixture timeout")
    with monkeypatch.context() as m:
        m.setattr(MetaBmShareConnector, "invite", fail)
        row = create(f)
        assert row["status"] == "FAILED"
    result = f["client"].post(f"{f['base']}/{row['id']}/verify").json()
    assert result["status"] == "FAILED" and result["error_code"] == "INVITE_UNCONFIRMED" and f["state"]["invite_count"] == 0


def test_other_customer_can_share_same_account_and_no_notifications_to_group(flow, monkeypatch):
    f = flow; f["state"]["member"] = False
    f["customer"].telegram_chat_id = "-100123456"; f["db"].commit()
    first = create(f)
    monkeypatch.setattr(MetaBmShareConnector, "find_email", lambda *args, **kwargs: {"id": "790"})
    response = f["client"].post(f["base"], json={**f["body"], "customer_id": f["other"].id, "target_value": "different@example.test"})
    assert response.status_code == 200 and response.json()["status"] == "ASSIGNED"
    assert f["db"].get(BmShareRequest, first["id"]).pending_outbox_id is None


def test_pending_expires_without_graph_calls(flow):
    f = flow; f["state"]["member"] = False; row = create(f)
    record = f["db"].get(BmShareRequest, row["id"])
    record.created_at = utcnow() - timedelta(hours=73); f["db"].commit()
    count = len(f["calls"])
    service.run_pending_shares(f["db"], connector_factory=f["connector"])
    assert record.status == "EXPIRED" and len(f["calls"]) == count


def test_staging_blocks_real_writes(flow, monkeypatch):
    f = flow; monkeypatch.setattr(settings, "app_env", "staging")
    assert f["client"].post(f["base"], json=f["body"]).status_code == 403
    assert f["calls"] == [] and service.run_pending_shares(f["db"])["status"] == "READ_ONLY"


@pytest.mark.parametrize("scope", ["account", "business", "empty", "outside"])
@pytest.mark.parametrize("mode", ["email", "partner_bm"])
def test_share_allowlist_checks_account_or_destination_before_meta(flow, monkeypatch, scope, mode):
    f = flow
    monkeypatch.setattr(settings, "app_env", "production")
    allowed = {"account": f["body"]["ad_account_id"], "business": "456" if mode == "email" else "555", "empty": "", "outside": "999999999"}[scope]
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", allowed)
    body = {**f["body"], "share_mode": mode, "target_value": f["body"]["target_value"] if mode == "email" else "555"}
    result = f["client"].post(f["base"], json=body)
    assert result.status_code == (403 if scope == "outside" else 200), result.text
    if scope == "outside":
        assert not f["calls"] and f["synced"].customer_id is None
    else:
        assert result.json()["status"] == "ASSIGNED"


def test_allowlist_change_blocks_verify_revoke_and_worker_without_changing_request(flow, monkeypatch):
    f = flow; f["state"]["member"] = False
    row = create(f)
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "999999999")
    f["state"]["member"] = True
    count = len(f["calls"])
    for action in ("verify", "revoke"):
        assert f["client"].post(f"{f['base']}/{row['id']}/{action}").status_code == 403
    assert service.run_pending_shares(f["db"], connector_factory=f["connector"])["checked"] == 0
    assert len(f["calls"]) == count
    assert f["db"].get(BmShareRequest, row["id"]).status == "PENDING_ACCEPT"
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", f["body"]["ad_account_id"])
    assert service.run_pending_shares(f["db"], connector_factory=f["connector"])["checked"] == 1
    assert f["db"].get(BmShareRequest, row["id"]).status == "ASSIGNED"


@pytest.mark.parametrize("edge", ["business_users", "assigned_users", "agencies"])
def test_permission_denial_offers_backup_with_original_meta_error(flow, edge):
    f = flow; f["state"]["deny_edge"] = edge
    f["synced"].owner_bm_id = "888"; f["db"].commit()
    result = create(f, **({"share_mode": "partner_bm", "target_value": "999"} if edge == "agencies" else {}))
    assert result["status"] == "FAILED" and result["backup_available"] is True
    assert "Requires business permission" in result["error_message"]
    assert "HTTP=403, code=200" in result["error_message"]
    assert f["synced"].owner_bm_id == "888"
    assert f["db"].scalar(select(AdAccountAssignment.id).where(AdAccountAssignment.customer_id == f["customer"].id)) is None


def test_meta_error_removes_credential_and_proof():
    from app.connectors.meta import MetaAPIError
    def handler(req):
        return httpx.Response(403, json={"error": {"code": 200, "message": "Denied fixture-token proof-value"}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        graph = MetaReviewConnector("fixture-token", client, lambda *args: None, include_error_details=True)
        with pytest.raises(MetaAPIError) as error:
            graph.request("members", "456/business_users", fields={"appsecret_proof": "proof-value"})
    assert "fixture-token" not in str(error.value) and "proof-value" not in str(error.value)
    assert "Denied" in str(error.value)


def test_notifications_are_single_flight_and_revalidate_contact(flow):
    f = flow; f["state"]["member"] = False
    row = create(f)
    assert service.deliver_share_notices(f["db"], f["notifier"]) == 1
    assert service.deliver_share_notices(f["db"], f["notifier"]) == 0
    assert f["notifier"].sent_messages[0]["chat_id"] == f["customer"].telegram_chat_id
    f["state"]["member"] = True
    f["client"].post(f"{f['base']}/{row['id']}/verify")
    f["customer"].telegram_chat_id = "123456789000"; f["db"].commit()
    assert service.deliver_share_notices(f["db"], f["notifier"]) == 0
    assert len(f["notifier"].sent_messages) == 1


def test_production_does_not_mark_mock_notifications_sent(flow, monkeypatch):
    f = flow; row = create(f)
    monkeypatch.setattr(settings, "app_env", "production")
    assert service.deliver_share_notices(f["db"], f["notifier"]) == 0
    outbox = f["db"].get(TelegramOutbox, f["db"].get(BmShareRequest, row["id"]).assigned_outbox_id)
    assert outbox.status == "BM_SHARE_PENDING"


def test_notification_network_timeout_is_not_retried(flow, monkeypatch):
    f = flow; row = create(f)
    def fail(*args):
        raise httpx.ReadTimeout("fixture")
    monkeypatch.setattr(f["notifier"], "send_message", fail)
    assert service.deliver_share_notices(f["db"], f["notifier"]) == 0
    outbox = f["db"].get(TelegramOutbox, f["db"].get(BmShareRequest, row["id"]).assigned_outbox_id)
    assert outbox.status == "FAILED" and outbox.attempts == 1
    assert service.deliver_share_notices(f["db"], f["notifier"]) == 0


def test_routes_require_auth(db):
    app = FastAPI(); app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    assert client.get("/ad-accounts/share-bm").status_code == 401
    assert client.post("/ad-accounts/share-bm", json={}).status_code == 401


@pytest.mark.parametrize("change,code,detail", [
    ({"business": {"id": "999"}}, "BM_MISMATCH", "BM sở hữu Meta=999"),
])
def test_account_preflight_reports_separate_reasons(change, code, detail):
    from app.connectors.meta_bm_share import BmShareValidationError
    info = {"id": "act_123", "account_status": 1, "business": {"id": "456"}, "user_tasks": ["MANAGE"], **change}
    def handler(req):
        assert req.method == "GET"
        return httpx.Response(200, json={"data": []} if req.url.path.endswith("ad_accounts") else info)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        graph = MetaBmShareConnector(MetaReviewConnector("fixture", client, lambda *args: None))
        with pytest.raises(BmShareValidationError) as error:
            graph.assert_account("123", "456")
        assert error.value.code == code and detail in str(error.value)


def test_unsettled_and_client_account_are_valid_for_permission_management():
    calls = []
    def handler(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/client_ad_accounts"):
            return httpx.Response(200, json={"data": [{"id": "act_123"}]})
        if req.url.path.endswith("/owned_ad_accounts"):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"id": "act_123", "account_status": 3, "business": {"id": "999"}, "user_tasks": ["MANAGE"]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = MetaBmShareConnector(MetaReviewConnector("fixture", client, lambda *args: None)).assert_account("123", "456")
    assert result["source_relation"] == "client" and result["owner_business_id"] == "999"
    assert any(p.endswith("/client_ad_accounts") for p in calls)


def test_unreadable_relation_is_not_reported_as_wrong_owner():
    from app.connectors.meta_bm_share import BmShareValidationError
    def handler(req):
        if req.url.path.endswith("ad_accounts"):
            return httpx.Response(403, json={"error": {"code": 200}})
        return httpx.Response(200, json={"id": "act_123", "account_status": 1, "user_tasks": ["MANAGE"]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(BmShareValidationError, match="chưa xác minh") as error:
            MetaBmShareConnector(MetaReviewConnector("fixture", client, lambda *args: None)).assert_account("123", "456")
        assert error.value.code == "BM_RELATION_UNVERIFIED"


@pytest.mark.parametrize("first_failure", ["manage", "scope", "business", "http403"])
def test_token_selection_skips_insufficient_oauth_and_uses_manager(flow, monkeypatch, first_failure):
    from types import SimpleNamespace
    f = flow; db = f["db"]
    row = service.create(db, SimpleNamespace(**f["body"], tasks=["ADVERTISE", "ANALYZE"]), f["staff"])
    first = f["via"]; first.token_status = "ACTIVE"; first.uid_live_status = "LIVE"
    second = ViaProfile(uid=uuid4().hex, profile_name="Manager", profile_dir="fixture", user_agent="test",
                        encrypted_credentials="", token_status="ACTIVE", uid_live_status="LIVE")
    db.add(second); db.commit()
    monkeypatch.setattr(service, "review_token", lambda db, vid: {first.id: "oauth-one", second.id: "oauth-two"}.get(vid))
    calls = []
    def handler(req):
        token = req.headers["Authorization"].split()[-1]
        calls.append((token, req.method, req.url.path))
        if req.method == "POST":
            return httpx.Response(200, json={"success": True})
        bad = token == "oauth-one"
        if bad and first_failure == "http403":
            return httpx.Response(403, json={"error": {"code": 200}})
        if req.url.path.endswith("/permissions"):
            scopes = ["business_management"] if bad and first_failure == "scope" else ["business_management", "ads_management"]
            return httpx.Response(200, json={"data": [{"permission": p, "status": "granted"} for p in scopes]})
        if req.url.path.endswith("/businesses"):
            return httpx.Response(200, json={"data": [] if bad and first_failure == "business" else [{"id": "456"}]})
        return httpx.Response(200, json={"id": "act_" + f["body"]["ad_account_id"], "business": {"id": "456"},
            "account_status": 1, "user_tasks": ["ANALYZE"] if bad else ["MANAGE"]})
    original_client = httpx.Client
    monkeypatch.setattr(service.httpx, "Client", lambda **kw: original_client(transport=httpx.MockTransport(handler)))
    try:
        with REAL_SHARE_CONNECTOR(db, row, f["staff"]) as graph:
            expected = "oauth-one" if first_failure == "manage" else "oauth-two"
            assert graph.graph.token == expected
            assert row.via_id == (first.id if first_failure == "manage" else second.id)
            graph.assign(f["body"]["ad_account_id"], "456", "789", ["ADVERTISE", "ANALYZE"])
        if first_failure != "manage":
            assert all(method == "GET" for token, method, _ in calls if token == "oauth-one")
        assert [(token, method) for token, method, _ in calls if method != "GET"] == [(expected, "POST")]
        assert any(token == "oauth-one" for token, _, _ in calls)
    finally:
        row.via_id = first.id; db.commit(); db.delete(second); db.commit()


def test_confirmed_meta_owner_fills_missing_bm_without_changing_customer(flow):
    f = flow; f["synced"].bm_id = None; f["synced"].owner_bm_id = None; f["db"].commit()
    result = create(f)
    assert result["status"] == "ASSIGNED"
    assert f["synced"].bm_id == "456" and f["synced"].owner_bm_id == "456"


@pytest.mark.parametrize("status", [1, 2, 3, 101, None])
def test_client_account_can_be_assigned_without_overwriting_parent_bm(flow, status):
    f = flow; f["state"].update(account_status=status, meta_owner="999", omit_tasks=True)
    f["synced"].bm_id = "777"; f["synced"].account_status = status if status is not None else 1; f["db"].commit()
    result = create(f)
    assert result["status"] == "ASSIGNED"
    assert f["synced"].bm_id == "777" and f["synced"].owner_bm_id == "999"
    account = f["db"].scalar(select(AdAccount).where(AdAccount.meta_ad_account_id == "act_" + f["body"]["ad_account_id"]))
    assert account.business_manager_id == "777"
    assert f["db"].scalar(select(StaffAuditLog.id).where(StaffAuditLog.staff_id == f["staff"].id, StaffAuditLog.action_type == "BM_SHARE_PRECHECK_WARNING"))
    assert any(c[0] == "POST" and c[1].endswith("/assigned_users") for c in f["calls"])


def test_existing_manual_token_remains_backup_after_oauth_scope_failure(flow, monkeypatch):
    from types import SimpleNamespace
    f = flow; db = f["db"]
    row = service.create(db, SimpleNamespace(**f["body"], tasks=["ADVERTISE", "ANALYZE"]), f["staff"])
    f["via"].token_status = "ACTIVE"; f["via"].access_token = "manual-fixture"; db.commit()
    monkeypatch.setattr(service, "review_token", lambda db, vid: "oauth-fixture" if vid == f["via"].id else None)
    calls = []
    def handler(req):
        token = req.headers["Authorization"].split()[-1]; calls.append((token, req.method))
        return httpx.Response(200, json={"data": []} if token == "oauth-fixture" else {
            "id": "act_" + f["body"]["ad_account_id"], "business": {"id": "456"}, "account_status": 1, "user_tasks": ["MANAGE"]})
    original = httpx.Client
    monkeypatch.setattr(service.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler)))
    with REAL_SHARE_CONNECTOR(db, row, f["staff"]) as graph:
        assert graph.graph.token == "manual-fixture"
    assert calls == [("oauth-fixture", "GET"), ("manual-fixture", "GET")]


def test_all_candidate_failures_include_via_and_database_bm_and_no_mutations(flow, monkeypatch):
    from types import SimpleNamespace
    from app.connectors.meta_bm_share import BmShareValidationError
    f = flow; db = f["db"]
    row = service.create(db, SimpleNamespace(**f["body"], tasks=["ADVERTISE", "ANALYZE"]), f["staff"])
    f["via"].token_status = "ACTIVE"; db.commit()
    monkeypatch.setattr(service, "review_token", lambda db, vid: "oauth-fixture" if vid == f["via"].id else None)
    calls = []
    def handler(req):
        calls.append(req.method)
        if req.url.path.endswith("/permissions"):
            return httpx.Response(200, json={"data": [{"permission": p, "status": "granted"} for p in ("ads_management", "business_management")]})
        if req.url.path.endswith("/businesses"):
            return httpx.Response(200, json={"data": [{"id": "456"}]})
        return httpx.Response(403, json={"error": {"code": 200, "message": "Requires business permission"}})
    original = httpx.Client
    monkeypatch.setattr(service.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(handler)))
    with pytest.raises(BmShareValidationError) as error:
        with REAL_SHARE_CONNECTOR(db, row, f["staff"]):
            pytest.fail("No token is authorized")
    assert error.value.code == "200"
    assert f"VIA #{f['via'].id}" in str(error.value) and "BM DB=456" in str(error.value)
    assert set(calls) == {"GET"} and row.attempts == 0


@pytest.mark.parametrize("tasks", [None, [], ["ANALYZE"]])
def test_owned_account_manage_precheck_is_advisory(tasks):
    def handler(req):
        info = {"id": "act_123", "business": {"id": "456"}, "account_status": 2}
        if tasks is not None:
            info["user_tasks"] = tasks
        return httpx.Response(200, json=info)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = MetaBmShareConnector(MetaReviewConnector("fixture", client, lambda *args: None)).assert_account("123", "456")
    assert result["source_relation"] == "owned"
    assert any("MANAGE" in warning for warning in result["warnings"])


def test_client_missing_bm_is_filled_with_selected_source(flow):
    f = flow; f["state"].update(account_status=3, meta_owner="999", omit_tasks=True)
    f["synced"].bm_id = None; f["db"].commit()
    result = create(f)
    assert result["status"] == "ASSIGNED"
    assert f["synced"].bm_id == "456" and f["synced"].owner_bm_id == "999"
    account = f["db"].get(AdAccount, f["db"].get(BmShareRequest, result["id"]).ad_account_id)
    assert account.business_manager_id == "456"


@pytest.mark.parametrize("flow", ["796211631483777"], indirect=True)
@pytest.mark.parametrize("mode", ["email", "partner_bm"])
@pytest.mark.parametrize("ownership", ["synced", "assignment", "both"])
def test_multiple_customers_share_access_without_changing_debt_owner(flow, mode, ownership):
    f = flow; db = f["db"]
    account = AdAccount(meta_ad_account_id="act_796211631483777", name="Shared access", status="ACTIVE", timezone_name="Asia/Ho_Chi_Minh")
    db.add(account); db.flush()
    if ownership != "assignment":
        f["synced"].customer_id = f["customer"].id
    manual = None
    if ownership != "synced":
        manual = AdAccountAssignment(ad_account_id=account.id, customer_id=f["customer"].id, valid_from=utcnow())
        db.add(manual)
    f["synced"].service_fee_rate = Decimal("0.0750")
    f["other"].telegram_chat_id = str(uuid4().int)[:14]
    f["other"].telegram_username = "other_" + uuid4().hex[:10]
    db.commit()
    f["state"]["members"] = [{"id": "789", "email": f["body"]["target_value"]}, {"id": "790", "email": "other@example.test"}]
    before_owner = f["synced"].customer_id
    first = create(f, share_mode=mode, target_value=f["body"]["target_value"] if mode == "email" else "555")
    second = create(f, customer_id=f["other"].id, share_mode=mode, target_value="other@example.test" if mode == "email" else "556")
    assert first["status"] == second["status"] == "ASSIGNED" and first["id"] != second["id"]
    assert f["synced"].customer_id == before_owner and f["synced"].service_fee_rate == Decimal("0.0750")
    assignments = db.scalars(select(AdAccountAssignment).where(AdAccountAssignment.ad_account_id == account.id)).all()
    assert len(assignments) == (1 if manual else 0)
    if manual:
        assert manual.customer_id == f["customer"].id and manual.valid_to is None
    assert db.get(BmShareRequest, second["id"]).assignment_id is None
    edge = "/assigned_users" if mode == "email" else "/agencies"
    assert sum(method == "POST" and path.endswith(edge) for method, path, _ in f["calls"]) == 2
    assert service.deliver_share_notices(db, f["notifier"]) == 2
    assert {item["chat_id"] for item in f["notifier"].sent_messages} == {f["customer"].telegram_chat_id, f["other"].telegram_chat_id}
    assert all("quyền truy cập Meta" in item["text"] for item in f["notifier"].sent_messages)
    result = f["client"].post(f"{f['base']}/{second['id']}/revoke").json()
    assert result["status"] == "REVOKED" and f["synced"].customer_id == before_owner
    if manual:
        assert manual.valid_to is None


def test_only_live_pending_pair_is_deduplicated(flow):
    f = flow; f["state"]["member"] = False
    first = create(f)
    count = len(f["calls"])
    duplicate = create(f, customer_id=f["other"].id, tasks=["MANAGE"])
    assert duplicate["id"] == first["id"] and len(f["calls"]) == count
    record = f["db"].get(BmShareRequest, first["id"])
    record.created_at = utcnow() - timedelta(hours=73); f["db"].commit()
    replacement = create(f, customer_id=f["other"].id)
    assert replacement["id"] != first["id"] and replacement["status"] == "PENDING_ACCEPT"
    assert record.status == "EXPIRED" and record.active_key is None


def test_failed_pair_can_be_submitted_again_without_erasing_history(flow):
    f = flow; f["state"]["denied"] = True
    first = create(f)
    f["state"]["denied"] = False
    second = create(f, customer_id=f["other"].id)
    assert first["status"] == "FAILED" and second["status"] == "ASSIGNED" and first["id"] != second["id"]
    assert f["db"].get(BmShareRequest, first["id"]).status == "FAILED"


def test_two_customers_can_hold_pending_requests_and_worker_finishes_both(flow):
    f = flow
    emails = [f["body"]["target_value"], "second@example.test"]
    f["state"].update(member=False, emails=emails, pending_emails=set())
    first = create(f)
    second = create(f, customer_id=f["other"].id, target_value=emails[1])
    assert first["status"] == second["status"] == "PENDING_ACCEPT"
    assert first["id"] != second["id"] and f["state"]["invite_count"] == 2
    assert f["synced"].customer_id is None
    f["state"]["members"] = [{"id": str(789 + index), "email": email} for index, email in enumerate(emails)]
    assert service.run_pending_shares(f["db"], connector_factory=f["connector"])["checked"] == 2
    assert all(f["db"].get(BmShareRequest, item["id"]).status == "ASSIGNED" for item in (first, second))
    assert f["synced"].customer_id == f["customer"].id
    account_id = f["db"].get(BmShareRequest, first["id"]).ad_account_id
    assignments = f["db"].scalars(select(AdAccountAssignment).where(AdAccountAssignment.ad_account_id == account_id)).all()
    assert len(assignments) == 1 and assignments[0].customer_id == f["customer"].id


def test_revoke_pending_accept_without_business_user_id_releases_active_key_and_allows_recreate(flow, monkeypatch):
    f = flow; f["state"]["member"] = False
    row = create(f)
    record = f["db"].get(BmShareRequest, row["id"])
    record.business_user_id = None
    record.invite_link = None
    f["db"].commit()
    with monkeypatch.context() as m:
        m.setattr(service, "share_connector", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not call Meta")))
        revoked = f["client"].post(f"{f['base']}/{row['id']}/revoke")
    assert revoked.status_code == 200 and revoked.json()["status"] == "REVOKED", revoked.text
    f["db"].refresh(record)
    assert record.status == "REVOKED" and record.active_key is None and record.completed_at is not None
    replacement = create(f)
    assert replacement["id"] != row["id"] and replacement["status"] == "PENDING_ACCEPT"
    assert replacement["business_user_id"] == "999"


def test_invite_without_id_or_link_fails_instead_of_empty_pending_accept(flow, monkeypatch):
    f = flow; f["state"]["member"] = False
    monkeypatch.setattr(MetaBmShareConnector, "invite", lambda self, business, email: {"success": True})
    row = create(f)
    assert row["status"] == "FAILED"
    assert row["error_code"] == "META_INVITE_EMPTY"
    assert row["error_message"]
    assert row["business_user_id"] is None and row["invite_link"] is None


def test_http_400_meta_error_preserves_code_subcode_and_message_without_token(flow, monkeypatch):
    f = flow; f["state"]["member"] = False
    act = f["body"]["ad_account_id"]

    def handler(req):
        if req.url.path.endswith(f"/act_{act}"):
            return httpx.Response(200, json={"id": f"act_{act}", "account_status": 1, "business": {"id": "456"}, "user_tasks": ["MANAGE"]})
        if req.url.path.endswith("/owned_ad_accounts"):
            return httpx.Response(200, json={"data": []})
        if req.url.path.endswith("/client_ad_accounts"):
            return httpx.Response(200, json={"data": [{"id": f"act_{act}"}]})
        if req.url.path.endswith("/business_users") and req.method == "POST":
            return httpx.Response(400, json={
                "error": {
                    "message": "(#100) Invalid parameter fixture-token EAAFixtureSecretToken1234567890 fb_dtsg=secret_dtsg",
                    "type": "OAuthException",
                    "code": 100,
                    "error_subcode": 1487390,
                    "error_user_title": "Không thể mời email",
                    "error_user_msg": "Email này không hợp lệ hoặc đã đạt giới hạn.",
                    "fbtrace_id": "AbCdEf123456",
                }
            })
        return httpx.Response(200, json={"data": []})

    @contextmanager
    def connector(*args, **kwargs):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            yield MetaBmShareConnector(MetaReviewConnector("fixture-token", client, lambda *args: None))

    monkeypatch.setattr(service, "share_connector", connector)
    row = create(f)
    assert row["status"] == "FAILED"
    assert row["error_code"] == "100"
    msg = row["error_message"]
    assert "HTTP=400" in msg and "code=100" in msg and "subcode=1487390" in msg and "fbtrace_id=AbCdEf123456" in msg
    assert "(#100) Invalid parameter" in msg
    assert "Không thể mời email" in msg
    assert "Email này không hợp lệ hoặc đã đạt giới hạn." in msg
    assert "fixture-token" not in msg
    assert "EAAFixtureSecretToken1234567890" not in msg
    assert "secret_dtsg" not in msg


@pytest.mark.parametrize("lock_minutes", [0, 14, 16, -5])
@pytest.mark.parametrize("business_user_id", [None, "999"])
def test_revoke_pending_bypasses_processing_lease(flow, monkeypatch, lock_minutes, business_user_id):
    f = flow; f["state"]["member"] = False
    created = create(f)
    row = f["db"].get(BmShareRequest, created["id"])
    before = utcnow() - timedelta(days=1)
    row.business_user_id = business_user_id
    row.processing_at = utcnow() - timedelta(minutes=lock_minutes)
    row.updated_at = before
    row.attempts = 7
    f["db"].commit()
    calls_before = len(f["calls"])
    monkeypatch.setattr(service, "share_connector", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("pending revoke must not call Meta")))
    response = f["client"].post(f"{f['base']}/{row.id}/revoke")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "REVOKED", response.text
    f["db"].refresh(row)
    assert row.status == "REVOKED" and row.active_key is None and row.processing_at is None
    assert row.completed_at > before and row.updated_at >= row.completed_at
    assert row.attempts == 7 and len(f["calls"]) == calls_before
    again = f["client"].post(f"{f['base']}/{row.id}/revoke")
    assert again.status_code == 200 and again.json()["status"] == "REVOKED"
    assert again.json()["updated_at"] == response.json()["updated_at"]
    history = f["client"].get(f["base"], params={"customer_id": f["customer"].id}).json()
    assert next(item for item in history["items"] if item["id"] == row.id)["status"] == "REVOKED"


@pytest.mark.parametrize("mode", ["email", "partner_bm"])
@pytest.mark.parametrize("status", ["FAILED", "PENDING_ACCEPT"])
def test_revoke_unassigned_request_is_local_and_fast(flow, monkeypatch, mode, status):
    from time import perf_counter
    f = flow; f["state"]["member"] = False
    created = create(f)
    row = f["db"].get(BmShareRequest, created["id"])
    row.status = status; row.share_mode = mode
    row.target_value = f["body"]["target_value"] if mode == "email" else "555"
    row.processing_at = utcnow(); row.error_code = "META_TIMEOUT"
    before = utcnow() - timedelta(days=1); row.updated_at = before
    f["db"].commit()
    calls_before = len(f["calls"])
    monkeypatch.setattr(service, "share_connector", lambda *args, **kwargs: pytest.fail("local revoke opened share_connector"))
    monkeypatch.setattr(MetaBmShareConnector, "assert_account", lambda *args, **kwargs: pytest.fail("local revoke called assert_account"))
    started = perf_counter()
    response = f["client"].post(f"{f['base']}/{row.id}/revoke")
    elapsed_ms = (perf_counter() - started) * 1000
    print(f"Local revoke {status}/{mode}: {elapsed_ms:.1f} ms")
    assert response.status_code == 200 and response.json()["status"] == "REVOKED", response.text
    assert len(f["calls"]) == calls_before
    f["db"].refresh(row)
    assert row.processing_at is None and row.active_key is None and row.error_code is None
    assert row.completed_at > before and row.updated_at >= row.completed_at


@pytest.mark.parametrize("mode", ["email", "partner_bm"])
@pytest.mark.parametrize("source", ["oauth", "manual"])
def test_assigned_revoke_only_calls_meta_delete(flow, monkeypatch, mode, source):
    f = flow
    created = create(f, share_mode=mode, target_value=f["body"]["target_value"] if mode == "email" else "555")
    row = f["db"].get(BmShareRequest, created["id"])
    f["via"].token_status = "ACTIVE"; f["via"].access_token = "manual-fixture"; f["db"].commit()
    monkeypatch.setattr(service, "review_token", lambda db, vid: "oauth-fixture" if source == "oauth" else None)
    monkeypatch.setattr(service, "share_connector", REAL_SHARE_CONNECTOR)
    monkeypatch.setattr(MetaBmShareConnector, "assert_account", lambda *args, **kwargs: pytest.fail("revoke must not precheck account"))
    monkeypatch.setattr(MetaBmShareConnector, "assert_oauth_access", lambda *args, **kwargs: pytest.fail("revoke must not precheck OAuth"))
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"success": True})
    original = httpx.Client
    monkeypatch.setattr(service.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handler)))
    response = f["client"].post(f"{f['base']}/{row.id}/revoke")
    assert response.status_code == 200 and response.json()["status"] == "REVOKED", response.text
    edge = "assigned_users" if mode == "email" else "agencies"
    assert calls == [("DELETE", f"/v26.0/act_{f['body']['ad_account_id']}/{edge}")]


def test_failed_with_confirmed_assignment_is_not_local_revoke(flow):
    f = flow; created = create(f)
    row = f["db"].get(BmShareRequest, created["id"])
    row.status = "FAILED"; f["db"].commit()
    count = len(f["calls"])
    response = f["client"].post(f"{f['base']}/{row.id}/revoke")
    assert response.status_code == 200 and response.json()["status"] == "REVOKED"
    assert [(method, path.rsplit("/", 1)[-1]) for method, path, _ in f["calls"][count:]] == [("DELETE", "assigned_users")]


@pytest.mark.parametrize("size", [1, 32, 254, 1000])
def test_generated_setting_keys_fit_legacy_limit(flow, size):
    from app.models.app_setting import AppSetting, hashed_setting_key
    from app.services.app_settings import ui_preferences_key, REGISTRY
    from app.services.meta_access_tier import cooldown_key, STATE_KEY
    business, email = "9" * size, "x" * size + "@example.test"
    lock = service._email_lock(flow["db"], business, email)
    assert lock is not None and len(lock[0]) <= 64
    assert flow["db"].get(AppSetting, lock[0]) is not None
    assert service._email_lock(flow["db"], business, email) is None
    keys = [lock[0], cooldown_key("fixture-token", "9" * size), cooldown_key("fixture-token", "*"),
            ui_preferences_key("u" * size), STATE_KEY, "META_TIER_STOP:" + uuid4().hex,
            "META_REVIEW_OAUTH_" + str(2**63 - 1), "META_ACCESS_OAUTH_" + str(2**63 - 1)]
    keys.extend(spec.key for spec in REGISTRY)
    assert all(len(key) <= 64 for key in keys)
    assert ui_preferences_key("default") == "UI_PREFERENCES:default"
    assert cooldown_key("fixture-token", "1") != cooldown_key("fixture-token", "2")
    assert cooldown_key("fixture-token", "1") != cooldown_key("other-fixture", "1")
    with pytest.raises(ValueError):
        hashed_setting_key("x" * 33, "value")
    flow["db"].delete(flow["db"].get(AppSetting, lock[0])); flow["db"].commit()


@pytest.mark.parametrize("propagate_db_error", [False, True])
def test_share_connector_recovers_failed_flush_before_recording_audit(flow, monkeypatch, propagate_db_error):
    from types import SimpleNamespace
    from sqlalchemy.exc import IntegrityError
    from app.models.app_setting import AppSetting
    f = flow; db = f["db"]
    row = service.create(db, SimpleNamespace(**f["body"], tasks=["ADVERTISE", "ANALYZE"]), f["staff"])
    f["via"].token_status = "ACTIVE"; f["via"].access_token = "manual-fixture"; db.commit()
    monkeypatch.setattr(service, "review_token", lambda *args: None)
    original = httpx.Client
    monkeypatch.setattr(service.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={
        "id": "act_" + f["body"]["ad_account_id"], "business": {"id": "456"}, "account_status": 1}))))
    with pytest.raises(ValueError) as failure:
        with REAL_SHARE_CONNECTOR(db, row, f["staff"]):
            db.add(AppSetting(key="flush-fixture", encrypted_value=None))
            if propagate_db_error:
                db.flush()
            with pytest.raises(IntegrityError):
                db.flush()
            assert not db.is_active
            raise ValueError("original failure")
    assert db.is_active and db.get(AppSetting, "flush-fixture") is None
    assert db.scalar(select(StaffAuditLog.id).where(StaffAuditLog.staff_id == f["staff"].id,
        StaffAuditLog.action_type == "META_REVIEW_MARKETING_CALL"))
    assert getattr(failure.value, "code", None) == ("DATABASE_ERROR" if propagate_db_error else None)


def test_database_flush_failure_returns_failed_request_instead_of_http500(flow, monkeypatch):
    from app.models.app_setting import AppSetting
    f = flow; db = f["db"]
    f["via"].token_status = "ACTIVE"; f["via"].access_token = "manual-fixture"; db.commit()
    monkeypatch.setattr(service, "review_token", lambda *args: None)
    monkeypatch.setattr(service, "share_connector", REAL_SHARE_CONNECTOR)
    original = httpx.Client
    monkeypatch.setattr(service.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={
        "id": "act_" + f["body"]["ad_account_id"], "business": {"id": "456"}, "account_status": 1}))))
    monkeypatch.setattr(MetaBmShareConnector, "find_email", lambda *args, **kwargs: {"id": "789"})
    def failed_assign(*args):
        db.add(AppSetting(key="flush-endpoint-fixture", encrypted_value=None))
        db.flush()
    monkeypatch.setattr(MetaBmShareConnector, "assign", failed_assign)
    response = create(f)
    assert response["status"] == "FAILED" and response["error_code"] == "DATABASE_ERROR"
    assert db.is_active and db.get(AppSetting, "flush-endpoint-fixture") is None
    assert db.get(BmShareRequest, response["id"]).processing_at is None
    assert db.scalar(select(StaffAuditLog.id).where(StaffAuditLog.staff_id == f["staff"].id,
        StaffAuditLog.action_type == "META_REVIEW_MARKETING_CALL"))


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_app_settings_key_migration_roundtrip(tmp_path, backend):
    import importlib.util
    import os
    from pathlib import Path
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    if backend == "postgresql":
        url = os.environ.get("ADSOS_TEST_KEY_MIGRATION_URL")
        if not url:
            pytest.skip("Set ADSOS_TEST_KEY_MIGRATION_URL to a separate empty test database.")
    else:
        url = f"sqlite:///{tmp_path / 'setting-key.db'}"
    engine = sa.create_engine(url)
    table = sa.Table("app_settings", sa.MetaData(), sa.Column("key", sa.String(64), primary_key=True),
                     sa.Column("encrypted_value", sa.Text(), nullable=False))
    table.create(engine)
    path = Path(__file__).resolve().parents[1] / "alembic/versions/p5e6f7a8b9c0_expand_app_settings_key.py"
    spec = importlib.util.spec_from_file_location("setting_key_migration", path)
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    def migrate(direction):
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                getattr(migration, direction)()
    def length():
        return next(column["type"].length for column in sa.inspect(engine).get_columns("app_settings") if column["name"] == "key")
    try:
        with engine.begin() as conn:
            conn.execute(table.insert().values(key="preserved", encrypted_value="fixture-ciphertext"))
        migrate("upgrade")
        assert length() == 128
        with engine.begin() as conn:
            conn.execute(table.insert().values(key="x" * 128, encrypted_value="fixture-long"))
        with pytest.raises(RuntimeError, match="longer than 64"):
            migrate("downgrade")
        assert length() == 128
        with engine.begin() as conn:
            conn.execute(table.delete().where(table.c.key == "x" * 128))
        migrate("downgrade")
        assert length() == 64
        migrate("upgrade")
        assert length() == 128
        with engine.connect() as conn:
            assert conn.scalar(sa.select(table.c.encrypted_value).where(table.c.key == "preserved")) == "fixture-ciphertext"
    finally:
        table.drop(engine)
        engine.dispose()


def test_legacy_email_lease_and_cooldown_remain_effective(flow):
    from hashlib import sha256
    from app.models.app_setting import AppSetting
    from app.services.meta_access_tier import cooling
    from app.services.via_manager import encrypt_via_credentials
    f = flow; db = f["db"]
    token = uuid4().hex
    legacy_lock = "BM_SHARE_EMAIL:" + sha256(f"456:{f['body']['target_value']}".encode()).hexdigest()
    legacy_cooldown = f"META_TIER_COOLDOWN:{sha256(token.encode()).hexdigest()}:*"
    encoded = encrypt_via_credentials({"until": (utcnow() + timedelta(minutes=15)).isoformat()})
    for key in (legacy_lock, legacy_cooldown):
        db.add(AppSetting(key=key, encrypted_value=encoded))
    db.commit()
    assert service._email_lock(db, "456", f["body"]["target_value"]) is None
    assert cooling(db, token, "123") is True
    for key in (legacy_lock, legacy_cooldown):
        db.delete(db.get(AppSetting, key))
    db.commit()


def test_long_ui_preference_key_preserves_legacy_values(flow):
    import json
    from app.models.app_setting import AppSetting
    from app.services.app_settings import _encrypt, get_ui_preferences, update_ui_preferences, ui_preferences_key
    db = flow["db"]; user = uuid4().hex * 3
    legacy = AppSetting(key="UI_PREFERENCES:" + user, encrypted_value=_encrypt(json.dumps({"display_currency": "USD"})))
    db.add(legacy); db.commit()
    assert get_ui_preferences(db, user)["display_currency"] == "USD"
    update_ui_preferences(db, {"display_currency": "VND"}, user_key=user)
    assert get_ui_preferences(db, user)["display_currency"] == "VND"
    assert db.get(AppSetting, ui_preferences_key(user)) is not None
    for key in (legacy.key, ui_preferences_key(user)):
        db.delete(db.get(AppSetting, key))
    db.commit()
