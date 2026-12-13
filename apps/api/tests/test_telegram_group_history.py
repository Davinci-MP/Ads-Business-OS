"""History capture, scoped retrieval and Copilot integration without live APIs."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.connectors.telegram import TelegramBotConnector
from app.core.security import resolve_staff_scope
from app.models.customer import Customer
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser
from app.models.team import StaffTeamAssignment, Team
from app.models.telegram import TelegramBotConfig, TelegramMessage
from app.services.ai.tools.base import ToolContext
from app.services.telegram_bot import TelegramBotAgent
from app.services.telegram_group_history import read_group_history
from app.services.telegram_group_watch import save_config

NOW = datetime(2026, 12, 13, 3, 0, tzinfo=timezone.utc)
GID, OTHER, WATCHED, TEAM, SHARED = "-100700001", "-100700002", "-100700003", "-100700004", "-100700005"


@pytest.fixture
def history(isolated_db):
    db = isolated_db
    team = Team(name="Assigned Team", group_chat_id=TEAM)
    admin = StaffUser(username="history-admin", role="ADMIN", password_hash="fixture")
    staff = StaffUser(username="history-staff", role="STAFF_OPS", password_hash="fixture")
    db.add_all([team, admin, staff])
    db.flush()
    a = Customer(name="Allowed customer", telegram_chat_id="888", group_chat_id=GID, team_id=team.id)
    b = Customer(name="Private customer", telegram_chat_id="999", group_chat_id=OTHER)
    db.add_all([a, b])
    db.flush()
    staff.assigned_customer_ids = [a.id]
    member = StaffMember(name="History employee", user_id=staff.id, telegram_chat_id="777")
    db.add(member)
    db.flush()
    db.add(StaffCustomerAssignment(staff_id=member.id, customer_id=a.id))
    db.add(TelegramBotConfig(admin_chat_id="900", is_active=True))
    save_config(db, [{"group_chat_id": WATCHED, "title": "Company watched group"}])
    db.commit()
    connector = TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900", "777", GID, TEAM])
    return SimpleNamespace(db=db, admin=admin, staff=staff, member=member, a=a, b=b, team=team, connector=connector,
                           agent=TelegramBotAgent(telegram_connector=connector))


def event(gid, mid, text, sender=888, moment=NOW, *, edited=None):
    message = {"message_id": mid, "date": int(moment.timestamp()),
               "chat": {"id": int(gid), "type": "supergroup", "title": "Payload group"},
               "from": {"id": sender, "first_name": f"Person {sender}", "username": f"user_{sender}"}, "text": text}
    if edited:
        message["edit_date"] = int(edited.timestamp())
    return {"update_id": mid, "edited_message" if edited else "message": message}


def reader(ctx, *, admin=True):
    return ToolContext(role="staff", staff_user_id=(ctx.admin if admin else ctx.staff).id)


@pytest.mark.parametrize("gid", [GID, TEAM, WATCHED])
def test_capture_all_sides_and_retry_identity_without_ai_or_telegram(history, monkeypatch, gid):
    ctx = history
    monkeypatch.setattr("app.services.ai.orchestrator.AIOrchestrator.process_chat", lambda *a, **kw: pytest.fail("group reached AI"))
    for mid, (sender, role) in enumerate([(888, "CUSTOMER"), (777, "STAFF"), (900, "ADMIN")], 1):
        update = event(gid, mid, f"conversation {mid}", sender)
        ctx.agent.process_update(ctx.db, update)
        ctx.agent.process_update(ctx.db, {**update, "update_id": mid + 1000})
        row = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.telegram_message_id == mid))
        assert row.sender_telegram_id == str(sender)
        assert row.sender_display_name == f"Person {sender}"
        assert row.sent_at == NOW and row.chat_id == gid
        assert row.sender_role == role
    assert len(ctx.db.scalars(select(TelegramMessage)).all()) == 3
    assert ctx.connector.sent_messages == []


def test_identity_is_per_chat_and_edits_do_not_duplicate_or_regress(history):
    ctx = history
    ctx.agent.process_update(ctx.db, event(GID, 1, "original"))
    row = ctx.db.scalar(select(TelegramMessage))
    row.is_read = True
    ctx.db.commit()
    ctx.agent.process_update(ctx.db, event(GID, 1, "latest", edited=NOW + timedelta(minutes=2)))
    ctx.agent.process_update(ctx.db, event(GID, 1, "stale", edited=NOW + timedelta(minutes=1)))
    ctx.agent.process_update(ctx.db, event(GID, 1, "original"))
    ctx.agent.process_update(ctx.db, event(WATCHED, 1, "same id other group"))
    rows = ctx.db.scalars(select(TelegramMessage).order_by(TelegramMessage.id)).all()
    assert len(rows) == 2
    assert "latest" in rows[0].text and rows[0].is_read is True
    assert rows[0].sent_at == NOW and rows[0].edited_at == NOW + timedelta(minutes=2)
    assert ctx.connector.sent_messages == []


def test_team_customer_mention_preserves_existing_inbox_assignment(history):
    ctx = history
    ctx.agent.process_update(ctx.db, event(TEAM, 1, "Allowed customer cần hỗ trợ", 777))
    assert ctx.db.scalar(select(TelegramMessage)).customer_id == ctx.a.id


def test_group_linked_as_primary_or_secondary_contact_is_also_recorded(history):
    import json

    ctx = history
    ctx.a.group_chat_id = None
    ctx.a.telegram_chat_id = GID
    ctx.a.extra_telegram_contacts_json = json.dumps([{"chat_id": SHARED, "username": ""}])
    ctx.db.commit()
    for mid, gid in enumerate([GID, SHARED], 1):
        ctx.agent.process_update(ctx.db, event(gid, mid, "linked contact group", 777))
        result = read_group_history(ctx.db, reader(ctx, admin=False), group_chat_id=gid)
        assert result["count"] == 1 and result["messages"][0]["customer_id"] == ctx.a.id
    assert ctx.connector.sent_messages == []


def test_sender_role_never_trusts_a_spoofed_username(history):
    ctx = history
    update = event(GID, 1, "ordinary text", 333)
    update["message"]["from"]["username"] = "user_900"
    ctx.agent.process_update(ctx.db, update)
    row = ctx.db.scalar(select(TelegramMessage))
    assert row.sender_role == "UNKNOWN" and row.sender_telegram_id == "333"


def test_known_legacy_staff_role_does_not_turn_a_whitelisted_customer_into_staff(history):
    ctx = history
    ctx.connector.allowed_chat_ids.update(["555", "888"])
    ctx.agent.process_update(ctx.db, event(GID, 1, "legacy employee", 555))
    ctx.agent.process_update(ctx.db, event(GID, 2, "known customer", 888))
    rows = ctx.db.scalars(select(TelegramMessage).order_by(TelegramMessage.id)).all()
    assert [row.sender_role for row in rows] == ["STAFF", "CUSTOMER"]


def test_equal_timestamps_use_telegram_order_even_when_updates_arrive_out_of_order(history):
    ctx = history
    for mid in [3, 1, 2]:
        ctx.agent.process_update(ctx.db, event(GID, mid, f"message {mid}"))
    result = read_group_history(ctx.db, reader(ctx), group_chat_id=GID)
    assert [m["telegram_message_id"] for m in result["messages"]] == [1, 2, 3]


def test_watched_media_and_anonymous_admin_keep_context_without_reply(history):
    ctx = history
    update = event(WATCHED, 1, "", 900)
    update["message"]["photo"] = [{"file_id": "fixture-photo"}]
    update["message"]["sender_chat"] = {"id": int(WATCHED), "title": "Anonymous group admin"}
    ctx.agent.process_update(ctx.db, update)
    row = ctx.db.scalar(select(TelegramMessage))
    assert "[Ảnh]" in row.text and row.sender_display_name == "Anonymous group admin"
    assert row.sender_telegram_id is None and row.sender_role == "UNKNOWN"
    assert row.sent_at == NOW and ctx.connector.sent_messages == []


def test_legacy_rows_keep_original_timestamp_unknown_and_use_recorded_time(history):
    ctx = history
    ctx.db.add(TelegramMessage(chat_id=GID, customer_id=None, text="legacy conversation", direction="INBOUND",
                               is_read=True, username="legacy_sender", created_at=NOW))
    ctx.db.commit()
    result = read_group_history(ctx.db, reader(ctx), group_chat_id=GID, from_date="2026-12-13", to_date="2026-12-13")
    item = result["messages"][0]
    assert item["sent_at"] is None and item["time_source"] == "recorded"
    assert item["sender_role"] == "UNKNOWN" and item["sender_display_name"] == "legacy_sender"


def test_history_includes_read_and_unread_null_customer_and_vn_day_boundaries(history):
    ctx = history
    for mid, hours in enumerate([-11, -10, 0, 13, 14], 1):
        ctx.agent.process_update(ctx.db, event(WATCHED, mid, f"note {mid}", moment=NOW + timedelta(hours=hours)))
    ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.telegram_message_id == 2)).is_read = True
    ctx.db.commit()
    result = read_group_history(ctx.db, reader(ctx), group_name="watched", from_date="2026-12-13", to_date="2026-12-13")
    assert result["status"] == "success"
    assert [m["telegram_message_id"] for m in result["messages"]] == [2, 3, 4]
    assert {m["is_read"] for m in result["messages"]} == {True, False}
    assert all(m["customer_id"] is None for m in result["messages"])
    assert "Person 888:" in result["transcript"] and "+07:00" in result["transcript"]


def test_customer_filter_includes_unassigned_staff_messages_in_own_group(history):
    ctx = history
    ctx.agent.process_update(ctx.db, event(GID, 1, "staff message", 777))
    row = ctx.db.scalar(select(TelegramMessage))
    row.customer_id = None
    row.is_read = True
    ctx.db.commit()
    result = read_group_history(ctx.db, reader(ctx, admin=False), customer_id=ctx.a.id)
    assert result["count"] == 1 and result["messages"][0]["customer_id"] is None


@pytest.mark.parametrize("filters", [{"group_chat_id": OTHER}, {"group_name": "Private"}, {"group_chat_id": WATCHED}])
def test_staff_cannot_read_unassigned_groups_or_watch_only_groups(history, filters):
    ctx = history
    ctx.agent.process_update(ctx.db, event(OTHER, 1, "private sentinel", 999))
    result = read_group_history(ctx.db, reader(ctx, admin=False), **filters)
    assert result["status"] == "forbidden" and result["http_status"] == 403
    assert "private sentinel" not in str(result)


def test_staff_scope_is_resolved_again_not_taken_from_tool_context(history):
    ctx = history
    forged_scope = ToolContext(role="staff", staff_user_id=ctx.staff.id, staff_role="ADMIN", allowed_customer_ids=[ctx.b.id])
    assert read_group_history(ctx.db, forged_scope, customer_id=ctx.b.id)["status"] == "forbidden"
    ctx.db.scalar(select(StaffCustomerAssignment)).is_active = False
    ctx.db.commit()
    assert read_group_history(ctx.db, forged_scope, group_chat_id=GID)["status"] == "forbidden"


def test_shared_group_requires_every_customers_scope_and_preserves_null_messages(history):
    ctx = history
    ctx.a.group_chat_id = SHARED
    ctx.b.group_chat_id = SHARED
    ctx.db.commit()
    ctx.agent.process_update(ctx.db, event(SHARED, 1, "joint thread", 900))
    assert read_group_history(ctx.db, reader(ctx, admin=False), group_chat_id=SHARED)["status"] == "forbidden"
    ctx.db.add(StaffCustomerAssignment(staff_id=ctx.member.id, customer_id=ctx.b.id))
    ctx.db.commit()
    result = read_group_history(ctx.db, reader(ctx, admin=False), group_chat_id=SHARED)
    assert result["count"] == 1 and result["messages"][0]["customer_id"] is None
    ctx.agent.process_update(ctx.db, event(SHARED, 2, "other customer message", 999))
    own = read_group_history(ctx.db, reader(ctx, admin=False), customer_id=ctx.a.id)
    assert own["count"] == 1 and "other customer message" not in str(own)


def test_team_scope_and_historical_other_customer_rows_fail_closed(history):
    ctx = history
    ctx.staff.assigned_customer_ids = []
    ctx.db.add(StaffTeamAssignment(staff_id=ctx.member.id, team_id=ctx.team.id, manage_full_team=True))
    ctx.db.commit()
    assert ctx.a.id in resolve_staff_scope(ctx.db, ctx.staff)["customer_ids"]
    ctx.agent.process_update(ctx.db, event(TEAM, 1, "team context", 900))
    assert read_group_history(ctx.db, reader(ctx, admin=False), group_chat_id=TEAM)["count"] == 1
    ctx.db.scalar(select(TelegramMessage)).customer_id = ctx.b.id
    ctx.db.commit()
    assert read_group_history(ctx.db, reader(ctx, admin=False), group_chat_id=TEAM)["count"] == 0


def test_pagination_latest_pages_are_chronological_and_keyword_is_literal(history):
    ctx = history
    ctx.db.add_all([TelegramMessage(chat_id=GID, text=f"history {i}", direction="INBOUND", sent_at=NOW + timedelta(seconds=i))
                    for i in range(205)])
    ctx.db.add(TelegramMessage(chat_id=GID, text="literal 100%_ marker", direction="INBOUND", sent_at=NOW))
    ctx.db.commit()
    first = read_group_history(ctx.db, reader(ctx), group_chat_id=GID)
    assert first["count"] == 50 and first["has_more"] and first["next_offset"] == 50
    second = read_group_history(ctx.db, reader(ctx), group_chat_id=GID, offset=50)
    assert not ({m["id"] for m in first["messages"]} & {m["id"] for m in second["messages"]})
    assert first["messages"][0]["sent_at"] < first["messages"][-1]["sent_at"]
    assert read_group_history(ctx.db, reader(ctx), limit=999)["count"] == 200
    assert read_group_history(ctx.db, reader(ctx), keyword="100%_")["count"] == 1


@pytest.mark.parametrize("filters", [{"from_date": "bad"}, {"from_date": "2026-12-14", "to_date": "2026-12-12"},
                                      {"offset": -1}, {"offset": 10001}, {"limit": "bad"}])
def test_invalid_filters_do_not_crash_tool(history, filters):
    assert read_group_history(history.db, reader(history), **filters)["status"] == "invalid_parameters"


@pytest.mark.parametrize("context", [ToolContext(role="customer", telegram_chat_id="888"),
                                     ToolContext(role="staff", staff_role="ADMIN"),
                                     ToolContext(role="staff", telegram_chat_id=GID)])
def test_unverified_or_group_chat_context_cannot_read_history(history, context):
    assert read_group_history(history.db, context, group_chat_id=GID)["status"] == "forbidden"


def test_private_telegram_admin_and_linked_staff_use_same_history_tool(history):
    ctx = history
    ctx.agent.process_update(ctx.db, event(WATCHED, 1, "watched conversation"))
    admin = ToolContext(role="staff", telegram_chat_id="900")
    staff = ToolContext(role="staff", telegram_chat_id="777")
    assert read_group_history(ctx.db, admin, group_chat_id=WATCHED)["count"] == 1
    assert read_group_history(ctx.db, staff, group_chat_id=WATCHED)["status"] == "forbidden"
    ctx.admin.is_active = False
    ctx.db.commit()
    assert read_group_history(ctx.db, reader(ctx), group_chat_id=WATCHED)["status"] == "forbidden"
