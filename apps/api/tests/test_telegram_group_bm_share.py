from contextlib import contextmanager
import json
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.connectors.meta import MetaAdsConnector
from app.connectors.meta_review import MetaReviewConnector
from app.connectors.meta_bm_share import MetaBmShareConnector
from app.connectors.telegram import TelegramBotConnector, TelegramAPIError
from app.core.config import settings
from app.models import AdAccount, AdAccountAssignment, BmShareRequest, Customer, SyncedAdAccount, ViaProfile
from app.models.customer import utcnow
from app.models.finance import TelegramOutbox
from app.models.staff import StaffMember, StaffUser
from app.models.team import Team, StaffTeamAssignment
from app.models.telegram import TelegramActivityLog
from app.models.telegram_bm_share import TelegramBmShareProposal as Proposal
from app.services import bm_shares, telegram_bm_shares as service
from app.services.telegram_bot import TelegramBotAgent


@pytest.fixture
def flow(db, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "meta_writes_enabled", True)
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "")
    tag = uuid4().hex
    group = "-" + str(uuid4().int)[:15]
    admin = str(uuid4().int)[:15]
    team = Team(name=tag, group_chat_id=group)
    owner = StaffUser(username=tag, full_name="Owner fixture", password_hash="fixture", role="OWNER", is_active=True)
    via = ViaProfile(uid=tag, profile_name="Fixture", profile_dir="fixture", user_agent="test", encrypted_credentials="")
    db.add_all([team, owner, via]); db.flush()
    customer = Customer(name="Group-" + tag, group_chat_id=group, team_id=team.id, is_active=True)
    other = Customer(name="Other-" + tag, is_active=True)
    member = StaffMember(name="Owner fixture", telegram_chat_id=admin, user_id=owner.id, status="ACTIVE")
    db.add_all([customer, other, member]); db.flush()
    aid = str(uuid4().int)[:16]; foreign = str(uuid4().int)[:17]
    account = SyncedAdAccount(act_id=aid, via_profile_id=via.id, customer_id=customer.id,
        name="Owned", bm_id="456", account_status=1, status_dot="LIVE", currency="VND")
    other_account = SyncedAdAccount(act_id=foreign, via_profile_id=via.id, customer_id=other.id,
        name="Do not disclose other customer", bm_id="999", account_status=1, status_dot="LIVE")
    db.add_all([account, other_account]); db.commit()
    telegram = TelegramBotConnector(admin_chat_id=admin, use_mock=True)
    bot = TelegramBotAgent(meta_connector=MetaAdsConnector(use_mock=True), telegram_connector=telegram)
    email = f"{tag}@example.test"
    state = {"member": False, "pending": False, "invites": 0, "assigns": 0}
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/business_users"):
            if request.method == "POST":
                state["invites"] += 1; state["pending"] = True
                return httpx.Response(200, json={"id": "111"})
            return httpx.Response(200, json={"data": [{"id": "789", "email": email}] if state["member"] else []})
        if request.url.path.endswith("/pending_users"):
            return httpx.Response(200, json={"data": [{"id": "111", "email": email}] if state["pending"] else []})
        if request.url.path.endswith("/assigned_users"):
            state["assigns"] += 1
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={"id": "act_" + aid, "account_status": 1,
            "user_tasks": ["MANAGE"], "business": {"id": "456"}})
    @contextmanager
    def connector(*args):
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            yield MetaBmShareConnector(MetaReviewConnector("fixture", client, lambda *args: None))
    monkeypatch.setattr(bm_shares, "share_connector", connector)
    yield locals()
    db.rollback()
    proposals = db.scalars(select(Proposal).where(Proposal.customer_id == customer.id)).all()
    notices = [oid for p in proposals for oid in p.notice_ids.values()]
    shares = db.scalars(select(BmShareRequest).where(BmShareRequest.customer_id == customer.id)).all()
    for row in shares:
        notices += [n for n in (row.pending_outbox_id, row.assigned_outbox_id) if n]
    canonical = [r.ad_account_id for r in shares]
    db.query(Proposal).filter_by(customer_id=customer.id).delete(synchronize_session=False)
    db.query(BmShareRequest).filter_by(customer_id=customer.id).delete(synchronize_session=False)
    db.query(AdAccountAssignment).filter(AdAccountAssignment.ad_account_id.in_(canonical)).delete(synchronize_session=False)
    db.query(AdAccount).filter(AdAccount.id.in_(canonical)).delete(synchronize_session=False)
    db.query(TelegramOutbox).filter(TelegramOutbox.id.in_(notices)).delete(synchronize_session=False)
    db.query(TelegramOutbox).filter(TelegramOutbox.chat_id.in_([group, admin])).delete(synchronize_session=False)
    db.delete(account); db.delete(other_account); db.delete(member); db.delete(customer); db.delete(other)
    db.delete(team); db.delete(via)
    # Audit rows can refer to owner; preserve history in tests just as production does.
    owner.is_active = False
    db.commit()


def message(f, text=None, group=None):
    return {"update_id": str(uuid4().int), "message": {"message_id": 1,
        "chat": {"id": int(group or f["group"]), "type": "supergroup", "title": "Nhóm khách"},
        "from": {"id": 555, "username": "customer"},
        "text": text or f"share TKQC act_{f['aid']} {f['foreign']} về mail {f['email']}"}}


def receive(f, **kwargs):
    result = f["bot"].process_update(f["db"], message(f, **kwargs))
    row = f["db"].get(Proposal, result["proposal_id"]) if result.get("proposal_id") else None
    return result, row


def callback(f, row, sender=None, action="a", chat=None, message_id=None):
    return {"update_id": str(uuid4().int), "callback_query": {"id": uuid4().hex,
        "data": f"bms:{action}:{row.id}:{row.nonce}", "from": {"id": int(sender or f["admin"]), "username": "approver"},
        "message": {"chat": {"id": int(chat or row.admin_chat_id), "type": "private"},
                    "message_id": int(message_id or row.admin_message_id)}}}


def test_group_mixed_ownership_only_proposes_own_live_account_and_plain_ids(flow):
    f = flow; result, row = receive(f)
    assert result["status"] == "pending_admin_approval"
    assert row.payload["matched_ids"] == [f["aid"]] and row.payload["rejected_ids"] == [f["foreign"]]
    assert f["calls"] == [] and f["db"].query(BmShareRequest).count() == 0
    card = f["telegram"].sent_messages[0]
    assert card["chat_id"] == f["admin"] and len(card["reply_markup"]["inline_keyboard"][0]) == 2
    assert all("act_" not in item["text"] for item in f["telegram"].sent_messages)
    assert "Do not disclose" not in card["text"]
    again, duplicate = receive(f)
    assert again["status"] == "duplicate" and duplicate.id == row.id
    assert len(f["telegram"].sent_messages) == 2


def test_unknown_and_ambiguous_groups_are_ignored(flow):
    f = flow
    assert receive(f, group="-100999999")[0]["status"] == "ignored"
    f["other"].group_chat_id = f["group"]; f["db"].commit()
    assert receive(f)[0]["status"] == "ignored"
    assert f["db"].query(Proposal).count() == 0 and not f["telegram"].sent_messages


def test_team_binding_requires_exactly_one_customer_and_extra_contact_can_bind(flow):
    f = flow; f["customer"].group_chat_id = None; f["db"].commit()
    assert service.bound_customer(f["db"], f["group"]).id == f["customer"].id
    f["other"].team_id = f["team"].id; f["db"].commit()
    assert service.bound_customer(f["db"], f["group"]) is None
    f["other"].team_id = None; f["team"].group_chat_id = None
    f["customer"].extra_telegram_contacts_json = json.dumps([{"chat_id": f["group"]}]); f["db"].commit()
    assert service.bound_customer(f["db"], f["group"]).id == f["customer"].id


def test_empty_ownership_does_not_create_admin_proposal(flow):
    f = flow
    result, row = receive(f, text=f"share TKQC {f['foreign']} về mail {f['email']}")
    assert result["status"] == "rejected" and row is None
    assert len(f["telegram"].sent_messages) == 1 and f["telegram"].sent_messages[0]["chat_id"] == f["group"]


def test_conflicting_canonical_assignment_is_not_proposed(flow):
    f = flow; db = f["db"]
    canonical = AdAccount(meta_ad_account_id="act_" + f["aid"], name="Conflict", status="ACTIVE", timezone_name="Asia/Ho_Chi_Minh")
    db.add(canonical); db.flush()
    assignment = AdAccountAssignment(ad_account_id=canonical.id, customer_id=f["other"].id, valid_from=utcnow())
    db.add(assignment); db.commit()
    try:
        assert receive(f)[0]["status"] == "rejected"
        assert not f["calls"]
    finally:
        db.delete(assignment); db.delete(canonical); db.commit()


def test_admin_approval_calls_existing_service_once_then_worker_assigns(flow, monkeypatch):
    f = flow; _, row = receive(f)
    original = bm_shares.create; calls = []
    def traced(db, payload, actor):
        calls.append((payload.customer_id, payload.ad_account_id, payload.business_id, payload.tasks, actor.id))
        return original(db, payload, actor)
    monkeypatch.setattr(bm_shares, "create", traced)
    approved = f["bot"].process_update(f["db"], callback(f, row))
    assert approved["status"] == "approved" and f["state"]["invites"] == 1
    assert calls == [(f["customer"].id, f["aid"], "456", ["ADVERTISE", "ANALYZE"], f["owner"].id)]
    assert f["bot"].process_update(f["db"], callback(f, row))["status"] == "duplicate"
    assert len(calls) == 1 and f["state"]["invites"] == 1
    edited = next(m for m in f["telegram"].sent_messages if m.get("method") == "editMessageText")
    assert edited["reply_markup"] == {"inline_keyboard": []} and "Đã duyệt bởi" in edited["text"]
    f["state"]["member"] = True
    bm_shares.run_pending_shares(f["db"], connector_factory=f["connector"], notifier=f["telegram"])
    request = f["db"].scalar(select(BmShareRequest).where(BmShareRequest.customer_id == f["customer"].id))
    assert request.status == "ASSIGNED" and f["state"]["assigns"] == 1


def test_regular_user_and_forwarded_card_cannot_approve(flow):
    f = flow; _, row = receive(f)
    for cb in (callback(f, row, sender="999"), callback(f, row, chat="999"), callback(f, row, message_id="999")):
        assert f["bot"].process_update(f["db"], cb)["status"] == "rejected"
    assert not f["calls"] and row.status == service.PENDING


def test_unprocessed_pending_share_is_not_reported_as_confirmed_invitation(flow, monkeypatch):
    f = flow; _, row = receive(f)
    monkeypatch.setattr(bm_shares, "process", lambda db, request_id, graph: db.get(BmShareRequest, request_id))
    assert f["bot"].process_update(f["db"], callback(f, row))["status"] == "failed"
    result = [m for m in f["telegram"].sent_messages if m["chat_id"] == f["group"]][-1]
    assert "chưa xác nhận" in result["text"] and f["state"]["invites"] == 0


@pytest.mark.parametrize("env,enabled,allowed", [("staging", True, ""), ("production", False, ""), ("production", True, "999")])
def test_callback_respects_guard_without_creating_share(flow, monkeypatch, env, enabled, allowed):
    f = flow; _, row = receive(f)
    monkeypatch.setattr(settings, "app_env", env); monkeypatch.setattr(settings, "meta_writes_enabled", enabled)
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", allowed)
    result = f["bot"].process_update(f["db"], callback(f, row))
    assert result["status"] == "blocked" and row.status == "BLOCKED"
    assert not f["calls"] and f["db"].query(BmShareRequest).count() == 0
    assert row.payload["error"] and "admin_blocked" in row.notice_ids


def test_ownership_and_group_binding_are_rechecked_at_approval(flow):
    f = flow; _, row = receive(f)
    f["account"].customer_id = f["other"].id; f["db"].commit()
    assert f["bot"].process_update(f["db"], callback(f, row))["status"] == "blocked"
    assert not f["calls"]


def test_rejection_never_calls_meta(flow):
    f = flow; _, row = receive(f)
    assert f["bot"].process_update(f["db"], callback(f, row, action="r"))["status"] == "rejected"
    assert row.status == "REJECTED" and not f["calls"]
    assert f["bot"].process_update(f["db"], callback(f, row))["status"] == "duplicate"


def test_leader_requires_linked_active_crm_user_and_full_own_team(flow):
    f = flow; db = f["db"]; member = f["member"]; owner = f["owner"]
    owner.role = "STAFF_OPS"
    assignment = StaffTeamAssignment(staff_id=member.id, team_id=f["team"].id,
                                     is_active=True, manage_full_team=True)
    db.add(assignment); db.commit()
    try:
        assert service.approval_actor(db, f["admin"], f["customer"], f["telegram"]) == owner
        assert service.approval_actor(db, f["admin"], f["other"], f["telegram"]) is None
        assignment.manage_full_team = False; db.commit()
        assert service.approval_actor(db, f["admin"], f["customer"], f["telegram"]) is None
        assignment.manage_full_team = True; member.user_id = None; db.commit()
        assert service.approval_actor(db, f["admin"], f["customer"], f["telegram"]) is None
        member.user_id = owner.id; member.status = "INACTIVE"; db.commit()
        assert service.approval_actor(db, f["admin"], f["customer"], f["telegram"]) is None
        member.status = "ACTIVE"; owner.role = "ADMIN"; db.commit()
        assert service.approval_actor(db, f["admin"], f["other"], f["telegram"]) == owner
    finally:
        db.delete(assignment); db.commit()


def test_configured_admin_chat_alone_does_not_grant_approval(flow):
    f = flow; f["telegram"].admin_chat_id = "999"
    assert service.approval_actor(f["db"], "999", f["customer"], f["telegram"]) is None


def test_group_rebound_after_card_blocks_meta_and_customer_result(flow):
    f = flow; _, row = receive(f)
    f["other"].group_chat_id = f["group"]; f["db"].commit()
    before = len([m for m in f["telegram"].sent_messages if m["chat_id"] == f["group"]])
    assert f["bot"].process_update(f["db"], callback(f, row))["status"] == "blocked"
    assert not f["calls"]
    assert len([m for m in f["telegram"].sent_messages if m["chat_id"] == f["group"]]) == before


def test_allowlisted_prefixed_account_can_be_approved(flow, monkeypatch):
    f = flow; f["account"].act_id = "act_" + f["aid"]; f["db"].commit()
    _, row = receive(f)
    monkeypatch.setattr(settings, "meta_write_allowlist_ids", "act_" + f["aid"])
    assert f["bot"].process_update(f["db"], callback(f, row))["status"] == "approved"
    assert f["state"]["invites"] == 1


def test_parser_requires_intent_and_email_and_preserves_id_order():
    assert service.parse_request("Chào bạn, abc@example.test") is None
    assert service.parse_request("share TKQC 123456789") is None
    assert service.parse_request("cấp lại TKQC act_123456789, 222222222, 123456789 đến ABC@example.test") == (
        "abc@example.test", ["123456789", "222222222"])


def test_uncertain_telegram_delivery_is_not_resent(flow, monkeypatch):
    f = flow
    def unavailable(*args, **kwargs):
        raise TelegramAPIError("fixture timeout")
    monkeypatch.setattr(f["telegram"], "send_message", unavailable)
    _, row = receive(f)
    notices = f["db"].scalars(select(TelegramOutbox).where(TelegramOutbox.id.in_(row.notice_ids.values()))).all()
    assert all(n.status == "FAILED" and n.attempts == 1 for n in notices)
    assert service.deliver(f["db"], f["telegram"]) == 0
    assert row.admin_message_id is None and not f["calls"]


def test_live_telegram_connector_captures_message_and_edits_same_card(flow, monkeypatch):
    f = flow
    @contextmanager
    def session():
        yield f["db"]
    monkeypatch.setattr("app.db.SessionLocal", session)
    monkeypatch.setattr("app.services.app_settings.telegram_delivery_paused", lambda db: False)
    requests = []
    def post(url, *, json, timeout):
        requests.append((url.rsplit("/", 1)[-1], json))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})
    monkeypatch.setattr("app.connectors.telegram.httpx.post", post)
    telegram = TelegramBotConnector(bot_token="fixture", use_mock=False)
    assert telegram.send_message("123", "TKQC act_456")["message_id"] == 42
    telegram.edit_message_text("123", "42", "Đã duyệt act_456", reply_markup={"inline_keyboard": []})
    assert requests == [("sendMessage", {"chat_id": "123", "text": "TKQC 456", "parse_mode": "HTML"}),
        ("editMessageText", {"chat_id": "123", "message_id": "42", "text": "Đã duyệt 456", "parse_mode": "HTML",
                             "reply_markup": {"inline_keyboard": []}})]
