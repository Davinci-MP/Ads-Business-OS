"""Tab Nhóm công ty dùng chung hàng đợi/duyệt/nhắc với Bot, không gọi Telegram thật."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import telegram_bot as api
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.main import app
from app.models.customer import Customer, get_customer_telegram_contacts
from app.models.finance import AuditLog
from app.models.staff import StaffUser
from app.models.telegram import TelegramGroupMember
from app.services import telegram_binding as binding, telegram_group_watch as watch, telegram_sync as sync
from app.services.app_settings import save_telegram_delivery_pause

BASE = "/api/v1/telegram"
GROUP = "-1007770001"


@pytest.fixture()
def web(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "telegram-sync-api-fixture-signing-key")
    connector = TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900"])
    monkeypatch.setattr(api, "get_configured_telegram_connector", lambda _: connector)
    users = [StaffUser(username=role.lower(), full_name=role, role=role, password_hash="unused", is_active=True)
             for role in ["ADMIN", "STAFF_OPS"]]
    db.add_all(users)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app, client=("203.0.113.9", 5000))
    client.headers["Authorization"] = "Bearer " + create_access_token(users[0].id)
    watch.save_config(db, [{"group_chat_id": GROUP, "title": "Nhóm công ty", "auto_remind": True}])
    db.commit()
    try:
        yield db, client, connector, users
    finally:
        app.dependency_overrides.clear()


def see(db, uid, name="Khách mới", username=None, group=GROUP):
    member = TelegramGroupMember(group_chat_id=group, telegram_user_id=str(uid), full_name=name, username=username)
    db.add(member)
    db.commit()
    return member


def ask(db, connector, uid, name="Khách riêng", username=None):
    assert sync.request_sync(db, connector, {"id": uid, "first_name": name, "username": username})[0]


def queue(client):
    response = client.get(BASE + "/unsynced")
    assert response.status_code == 200, response.text
    return {r["tg_user_id"]: r for r in response.json()["items"]}


def resolve(client, uid, action="ignore", customer=None):
    return client.post(BASE + "/bindings/resolve", json={"tg_user_id": uid, "action": action, "customer_id": customer})


@pytest.mark.parametrize("path,method,body", [
    ("/unsynced", "get", None), ("/remind-next", "post", {}),
    ("/bindings/resolve", "post", {"tg_user_id": "111", "action": "ignore"}),
])
def test_new_routes_reject_anonymous_and_staff(web, path, method, body):
    db, client, _, users = web
    for headers, status in [({}, 401), ({"Authorization": "Bearer " + create_access_token(users[1].id)}, 403)]:
        remote = TestClient(app, client=("203.0.113.9", 5000))
        response = remote.request(method, BASE + path, json=body, headers=headers)
        assert response.status_code == status


def test_queue_merges_private_requests_and_observed_members_with_suggestions(web):
    db, client, connector, _ = web
    customer = Customer(name="Minh Anh", telegram_username="declared")
    db.add(customer); db.commit()
    see(db, 111, "Minh Anh")
    see(db, 111, "Minh Anh", group="-1007770002")
    see(db, 112, "Người yêu cầu", "declared")
    ask(db, connector, 112, "Người yêu cầu", "declared")
    ask(db, connector, 113, "Người chat riêng")
    see(db, 900, "Admin")
    found = queue(client)
    assert set(found) == {"111", "112", "113"}
    assert found["111"]["suggested_customer_id"] == customer.id
    assert found["111"]["source_group_title"] == "Nhóm công ty"
    assert found["112"]["status"] == "pending_approval"
    assert found["112"]["suggested_customer_id"] == customer.id
    assert found["113"]["full_name"] == "Người chat riêng"
    assert found["113"]["source_group_id"] is None


def test_primary_binds_observed_user_without_request_and_rejects_stale_retry(web):
    db, client, _, _ = web
    customer = Customer(name="Khách A")
    db.add(customer); db.commit()
    see(db, 121, username="khach_a")
    done = resolve(client, 121, "bind_primary", customer.id)
    assert done.status_code == 200 and done.json()["card_synced"] is None
    assert get_customer_telegram_contacts(customer) == [{"chat_id": "121", "username": "khach_a"}]
    assert queue(client) == {}
    assert resolve(client, "121", "bind_primary", customer.id).status_code == 409
    audit = db.query(AuditLog).filter_by(action=binding.BOUND_ACTION).one()
    assert audit.actor == "web:admin"


def test_primary_never_overwrites_and_secondary_keeps_primary(web):
    db, client, connector, _ = web
    customer = Customer(name="Khách đã gắn", telegram_chat_id="80", telegram_username="primary")
    db.add(customer); db.commit()
    ask(db, connector, 122, "Khách đã gắn", "secondary")
    assert queue(client)["122"]["suggested_customer_id"] == customer.id
    refused = resolve(client, "122", "bind_primary", customer.id)
    assert refused.status_code == 400 and "ID chính" in refused.json()["detail"]
    assert connector.sent_messages[-1].get("method") != "editMessageText"
    assert resolve(client, "122", "bind_secondary", customer.id).status_code == 200
    assert get_customer_telegram_contacts(customer) == [
        {"chat_id": "80", "username": "primary"}, {"chat_id": "122", "username": "secondary"}]
    assert queue(client) == {}
    # Nút cũ trên Bot không được gắn người đã duyệt sang khách khác.
    other = Customer(name="Khách khác"); db.add(other); db.commit()
    assert not binding.handle_admin_callback(db, connector, f"adm_bind:122:{other.id}", 900, 7, "tg:900")[0]
    assert not get_customer_telegram_contacts(other)


def test_web_ignore_locks_all_saved_cards_and_bot_result_disappears_on_web(web):
    db, client, connector, _ = web
    ask(db, connector, 123)
    first = db.query(AuditLog).filter_by(action=binding.SYNC_ACTION).one()
    # Có thể có nhiều thẻ sau các lần /myid cách nhau hơn 24h.
    first.created_at -= timedelta(days=2); db.commit()
    ask(db, connector, 123)
    done = resolve(client, "123")
    assert done.status_code == 200 and done.json()["card_synced"] is True
    edits = [m for m in connector.sent_messages if m.get("method") == "editMessageText"]
    assert len(edits) == 2 and all(m["reply_markup"] == {"inline_keyboard": []} for m in edits)
    assert queue(client) == {}
    ask(db, connector, 124)
    assert binding.handle_admin_callback(db, connector, "adm_ignore:124", 900, 7, "tg:900")[0]
    assert queue(client) == {}


def test_card_failure_returns_warning_after_committed_binding(web, monkeypatch):
    db, client, connector, _ = web
    customer = Customer(name="Khách A"); db.add(customer); db.commit()
    ask(db, connector, 125)
    def fail(*args, **kwargs):
        raise TelegramAPIError("unavailable")
    monkeypatch.setattr(connector, "edit_message_text", fail)
    result = resolve(client, "125", "bind_primary", customer.id)
    assert result.status_code == 200 and result.json()["card_synced"] is False
    db.expire_all()
    assert db.get(Customer, customer.id).telegram_chat_id == "125"
    assert queue(client) == {}


def test_ignore_queued_user_stops_bot_reminders(web):
    db, client, connector, _ = web
    see(db, 126)
    assert resolve(client, "126").status_code == 200
    assert not sync.unsynced_members(db, connector, [GROUP]) and queue(client) == {}


def test_legacy_request_without_card_metadata_warns_and_stale_bot_button_is_refused(web):
    db, client, connector, _ = web
    db.add(AuditLog(actor="tg:130", action=binding.SYNC_ACTION, entity_type="telegram_user",
                    entity_id="130", detail={"username": "legacy"}))
    db.commit()
    response = resolve(client, "130")
    assert response.status_code == 200 and response.json()["card_synced"] is False
    customer = Customer(name="Khách A"); db.add(customer); db.commit()
    assert not binding.handle_admin_callback(db, connector, f"adm_bind:130:{customer.id}", 900, 7, "tg:900")[0]
    assert not get_customer_telegram_contacts(customer)


def test_bot_binding_is_reflected_on_web(web):
    db, client, connector, _ = web
    customer = Customer(name="Khách A"); db.add(customer); db.commit()
    ask(db, connector, 131, "Khách A", "khach_a")
    assert "131" in queue(client)
    assert binding.handle_admin_callback(db, connector, f"adm_bind:131:{customer.id}", 900, 7, "tg:900")[0]
    assert queue(client) == {}


def test_remind_uses_bot_cooldown_count_and_pause(web):
    db, client, connector, _ = web
    see(db, 127)
    assert client.post(BASE + "/remind-next").status_code == 200
    assert len(connector.sent_messages) == 1
    assert queue(client)["127"]["remind_count"] == 1
    assert queue(client)["127"]["last_reminded_at"]
    client.post(BASE + "/remind-next")
    assert len(connector.sent_messages) == 1
    see(db, 128)
    save_telegram_delivery_pause(db, True)
    response = client.post(BASE + "/remind-next")
    assert "tạm ngưng" in response.json()["message"] and len(connector.sent_messages) == 1


@pytest.mark.parametrize("body", [
    {"tg_user_id": "abc", "action": "ignore"}, {"tg_user_id": "129", "action": "invalid"},
    {"tg_user_id": "129", "action": "bind_primary"},
])
def test_invalid_resolutions_do_not_modify_data(web, body):
    db, client, _, _ = web
    see(db, 129)
    assert client.post(BASE + "/bindings/resolve", json=body).status_code == 422
    assert "129" in queue(client)
