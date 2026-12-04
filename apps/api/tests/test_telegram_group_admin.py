"""API quản lý nhóm trên web: quyền, danh sách, bật nhắc, cấu hình, đặt lại, đồng bộ thẻ."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import telegram_bot as api
from app.db import get_db
from app.main import app
from app.models.finance import AuditLog
from app.models.telegram import TelegramGroup
from app.services import telegram_group_watch as watch, telegram_sync as sync
from app.services.telegram_bm_shares import bound_customer
from tests.test_telegram_binding import admin, callbacks, crm  # noqa: F401
from tests.test_telegram_groups import GID, add_staff, groups, membership  # noqa: F401
from tests.test_telegram_ops_batch import add_customer, bot, clean, watch_group  # noqa: F401
from tests.test_telegram_quiet_groups import say
from tests.test_telegram_sync import db_clean  # noqa: F401

BASE = "/api/v1/telegram/groups"


@pytest.fixture()
def web(groups, monkeypatch):
    connector = bot()
    monkeypatch.setattr(api, "get_configured_telegram_connector", lambda db: connector)
    app.dependency_overrides[get_db] = lambda: groups
    try:
        yield groups, TestClient(app), connector
    finally:
        app.dependency_overrides.clear()


def listing(client):
    response = client.get(BASE)
    assert response.status_code == 200
    return {g["group_chat_id"]: g for g in response.json()["groups"]}


def configure(client, mode, customer_id=None, gid=GID):
    return client.post(f"{BASE}/{gid}/configure", json={"mode": mode, "customer_id": customer_id})


def toggle(client, enabled, gid=GID):
    return client.patch(f"{BASE}/{gid}/auto-remind", json={"enabled": enabled})


def test_group_routes_require_admin(web):
    remote = TestClient(app, client=("203.0.113.9", 5000))
    assert remote.get(BASE).status_code == 401
    assert toggle(remote, True).status_code == 401
    assert configure(remote, "shared").status_code == 401
    assert remote.post(f"{BASE}/{GID}/reset").status_code == 401


def test_listing_reports_mode_counts_and_outsider_warning(web):
    db, client, _ = web
    membership(db, by=555)
    watch_group(db, auto_remind=False, group="-1007770009")  # chỉ có trong danh sách theo dõi
    found = listing(client)
    assert found[GID]["mode"] == "unconfigured" and found[GID]["added_by_outsider"] is True
    assert found["-1007770009"]["mode"] == "shared" and found["-1007770009"]["added_by_outsider"] is None
    assert configure(client, "shared").status_code == 200
    say(db, "chào", 6901)
    group = listing(client)[GID]
    assert (group["mode"], group["auto_remind_enabled"], group["unsynced_count"], group["known_members"]) == (
        "shared", True, 1, 1)


def test_adder_who_is_active_staff_is_not_flagged(web):
    db, client, _ = web
    add_staff(db, 6902)
    membership(db, by=6902)
    assert listing(client)[GID]["added_by_outsider"] is False


def test_bind_from_web_edits_the_open_card_and_refuses_overwrite(web):
    db, client, connector = web
    first, second = add_customer(db, "OPS-Shop"), add_customer(db, "OPS-Other")
    membership(db)
    card_id = db.query(TelegramGroup).one().card_message_id
    assert card_id is not None
    done = configure(client, "dedicated", first.id)
    assert done.status_code == 200 and done.json()["card_synced"] is True
    edit = connector.sent_messages[-1]
    assert (edit["method"], edit["message_id"], edit["chat_id"]) == ("editMessageText", str(card_id), "900")
    assert callbacks(edit) == [f"grp_reset:{GID}"]
    assert bound_customer(db, GID).id == first.id
    for mode, customer_id in (("dedicated", second.id), ("shared", None), ("internal", None)):
        refused = configure(client, mode, customer_id)
        assert refused.status_code == 400 and "<" not in refused.json()["detail"]
    # Nút cũ trên Telegram cũng không ghi đè được.
    assert "đã gắn cho khách" in admin(db, f"grp_bind:{GID}:{second.id}")[-1]["text"]
    assert "đang gắn cho khách" in admin(db, f"grp_ignore:{GID}")[-1]["text"]
    assert db.query(AuditLog).filter_by(action="TELEGRAM_GROUP_BOUND").one().actor == "web:admin"


def test_auto_remind_on_linked_group_keeps_it_linked(web):
    db, client, _ = web
    customer = add_customer(db, "OPS-Shop")
    membership(db)
    assert toggle(client, True).status_code == 400  # chưa cấu hình thì không bật được
    configure(client, "dedicated", customer.id)
    assert toggle(client, True).json()["auto_remind_enabled"] is True
    group = listing(client)[GID]
    assert (group["mode"], group["auto_remind_enabled"]) == ("dedicated", True)
    say(db, "chào", 6903)
    assert "u6903" in sync.remind_next(db, bot(), manual=True)
    # /sync_group vẫn báo là nhóm của khách, không nhầm thành nhóm công ty.
    assert "đã được gắn sẵn" in say(db, "/sync_group", 900)[-1]["text"]
    assert toggle(client, False).status_code == 200
    assert listing(client)[GID]["auto_remind_enabled"] is False


def test_reset_unbinds_stops_watching_and_restores_card(web):
    db, client, connector = web
    membership(db)
    configure(client, "shared")
    done = client.post(f"{BASE}/{GID}/reset")
    assert done.status_code == 200 and done.json()["card_synced"] is True
    assert f"grp_pick:{GID}:0" in callbacks(connector.sent_messages[-1])
    assert watch.get_config(db) == [] and listing(client)[GID]["mode"] == "unconfigured"
    assert configure(client, "internal").status_code == 200
    assert listing(client)[GID]["mode"] == "internal"
    assert toggle(client, True).status_code == 400


def test_card_edit_failure_does_not_undo_the_change(web, monkeypatch):
    db, client, connector = web
    membership(db)

    def broken(*_args, **_kwargs):
        raise RuntimeError("telegram")

    monkeypatch.setattr(connector, "edit_message_text", broken)
    done = configure(client, "shared")
    assert done.status_code == 200 and done.json()["card_synced"] is False
    assert listing(client)[GID]["mode"] == "shared"


def test_unknown_group_and_bad_input(web):
    db, client, _ = web
    assert toggle(client, True, gid="-1000000001").status_code == 404
    assert client.post(f"{BASE}/-1000000001/reset").status_code == 404
    assert configure(client, "xoa").status_code == 422
    assert client.patch(f"{BASE}/{GID}/auto-remind", json={"enabled": "yes"}).status_code == 422
    watch_group(db, auto_remind=False, group="-1007770009")
    refused = configure(client, "shared", gid="-1007770009")
    assert refused.status_code == 400 and "/sync_group" in refused.json()["detail"]
