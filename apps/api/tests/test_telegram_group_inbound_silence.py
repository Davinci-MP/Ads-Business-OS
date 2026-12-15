"""Group messages stay in the DB inbox, without Telegram echoes or forwarding."""
from itertools import count
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.connectors.telegram import TelegramBotConnector
from app.models.customer import Customer
from app.models.staff import StaffCustomerAssignment, StaffMember
from app.models.team import StaffTeamAssignment, Team
from app.models.telegram import TelegramMessage
from app.services.ai.orchestrator import AIOrchestrator
from app.services.telegram_bot import TelegramBotAgent

GROUP_ID = -100200300
OTHER_GROUP_ID = -100200301


@pytest.fixture
def inbox(isolated_db, monkeypatch):
    db = isolated_db
    team = Team(name="Quiet team")
    customer = Customer(name="Quiet customer", telegram_chat_id="888", telegram_username="quiet_customer")
    staff = [StaffMember(name="Private recipient", telegram_chat_id="777"),
             StaffMember(name="Misconfigured group recipient", telegram_chat_id=str(OTHER_GROUP_ID))]
    db.add_all([team, customer, *staff])
    db.flush()
    customer.team_id = team.id
    for member in staff:
        db.add(StaffTeamAssignment(staff_id=member.id, team_id=team.id))
        db.add(StaffCustomerAssignment(staff_id=member.id, customer_id=customer.id))
    db.commit()
    monkeypatch.setattr(AIOrchestrator, "process_chat", lambda *a, **kw: pytest.fail("Group message reached AI"))
    connector = TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900", "777", str(GROUP_ID)])
    return SimpleNamespace(db=db, team=team, customer=customer, connector=connector,
                           agent=TelegramBotAgent(telegram_connector=connector), ids=count(1))


def message(ctx, text, *, sender=888, chat_type="supergroup", edited=False):
    update_id = next(ctx.ids)
    return {"update_id": update_id, "edited_message" if edited else "message": {
        "message_id": update_id, "chat": {"id": GROUP_ID, "type": chat_type, "title": "Quiet group"},
        "from": {"id": sender, "first_name": "Fixture", "username": f"fixture_{sender}"}, "text": text}}


@pytest.mark.parametrize("binding", ["team", "customer", "unlinked"])
@pytest.mark.parametrize("chat_type", ["group", "supergroup"])
@pytest.mark.parametrize("sender", [900, 777, 888, 999])
def test_normal_group_messages_never_echo_or_forward_for_any_sender(inbox, binding, chat_type, sender):
    ctx = inbox
    if binding == "team":
        ctx.team.group_chat_id = str(GROUP_ID)
    elif binding == "customer":
        ctx.customer.group_chat_id = str(GROUP_ID)
    ctx.db.commit()
    text = "@example_bot kiểm tra giúp khách, không nhắc lại nội dung"
    result = ctx.agent.process_update(ctx.db, message(ctx, text, sender=sender, chat_type=chat_type))
    assert result is not None
    assert ctx.connector.sent_messages == []  # No send to the origin, Admin, staff or any other group.
    rows = ctx.db.scalars(select(TelegramMessage)).all()
    if binding == "unlinked":  # D-099: nhóm chưa gắn vẫn được ghi thụ động, không gắn khách, vẫn im lặng
        assert len(rows) == 1 and rows[0].customer_id is None and rows[0].direction == "INBOUND"
    else:
        assert len(rows) == 1 and rows[0].direction == "INBOUND"
        expected_customer_id = ctx.customer.id if binding == "customer" or sender == 888 else None
        assert rows[0].customer_id == expected_customer_id
        assert text in rows[0].text


def test_misconfigured_admin_group_receives_no_copy_even_after_edits_or_a_burst(inbox):
    ctx = inbox
    ctx.team.group_chat_id = str(GROUP_ID)
    ctx.connector.admin_chat_id = str(OTHER_GROUP_ID)
    ctx.db.commit()
    for i in range(12):
        result = ctx.agent.process_update(ctx.db, message(ctx, f"ordinary message {i}", edited=bool(i % 2)))
        assert result["inbox_saved"] is True
    assert ctx.connector.sent_messages == []
    assert len(ctx.db.scalars(select(TelegramMessage)).all()) == 12


def test_customer_text_containing_received_is_stored_without_becoming_an_echo(inbox):
    ctx = inbox
    ctx.customer.group_chat_id = str(GROUP_ID)
    ctx.db.commit()
    text = "fixture-host received: @example_user nội dung kiểm thử"
    ctx.agent.process_update(ctx.db, message(ctx, text))
    assert ctx.connector.sent_messages == []
    assert text in ctx.db.scalar(select(TelegramMessage.text))


def test_signed_webhook_records_group_messages_without_sending_copies(inbox, monkeypatch):
    from fastapi.testclient import TestClient

    from app.core.config import settings
    from app.db import get_db
    from app.main import app

    ctx = inbox
    ctx.customer.group_chat_id = str(GROUP_ID)
    ctx.db.commit()
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: ctx.db)
    monkeypatch.setattr(settings, "telegram_webhook_secret", "group-inbound-test-secret")
    monkeypatch.setattr("app.api.v1.telegram_bot.get_configured_telegram_connector", lambda _: ctx.connector)
    client = TestClient(app)
    try:
        assert client.post("/api/v1/telegram/webhook", json=message(ctx, "unauthenticated")).status_code == 403
        for i in range(3):
            response = client.post(
                "/api/v1/telegram/webhook",
                headers={"X-Telegram-Bot-Api-Secret-Token": settings.telegram_webhook_secret},
                json=message(ctx, f"fixture-host received: @example_user message {i}"),
            )
            assert response.status_code == 200
            assert response.json()["result"]["inbox_saved"] is True
            assert "received:" not in response.text
    finally:
        client.close()
    assert ctx.connector.sent_messages == []
    assert len(ctx.db.scalars(select(TelegramMessage)).all()) == 3


def test_retired_server_echo_poller_never_contacts_telegram(monkeypatch, capsys):
    import runpy
    from pathlib import Path
    import urllib.request

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fixture-retired-bot-token")

    def reject_request(*args, **kwargs):
        pytest.fail("Retired echo poller must never poll or send Telegram messages")

    monkeypatch.setattr(urllib.request, "urlopen", reject_request)
    script = Path(__file__).resolve().parents[3] / "infra/server/retired-telegram-bot.py"
    runpy.run_path(str(script), run_name="__main__")
    assert "received:" not in capsys.readouterr().out
