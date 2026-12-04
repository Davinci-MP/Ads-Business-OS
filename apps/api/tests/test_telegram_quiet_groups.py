"""Trong nhóm: im lặng với khách, nghe ngầm, và chỉ xoá thẻ của chính bot."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from app.models.telegram import TelegramGroup, TelegramGroupMember
from app.services import telegram_sync as sync
from app.services.telegram_bot import TelegramBotAgent
from app.services.telegram_groups import delete_expired_menus
from tests.test_telegram_binding import callbacks, crm  # noqa: F401
from tests.test_telegram_groups import GID, add_staff, groups  # noqa: F401
from tests.test_telegram_ops_batch import add_customer, bot, clean, press  # noqa: F401
from tests.test_telegram_sync import db_clean  # noqa: F401


def say(db, text, user_id, connector=None):
    connector = connector or bot()
    connector.delete_message = lambda chat, mid: pytest.fail("không được xoá tin của người dùng")
    TelegramBotAgent(telegram_connector=connector).process_update(db, {
        "update_id": time.time_ns(),
        "message": {"message_id": 5, "text": text,
                    "from": {"id": user_id, "first_name": "Khach", "username": f"u{user_id}"},
                    "chat": {"id": int(GID), "type": "supergroup", "title": "Nhóm"}}})
    return connector.sent_messages


@pytest.mark.parametrize("text", [
    "chào shop", "/menu", "/start", "/tk", "/ext", "/sync_group", "/khoatk 1", "/myid", "/unsynced",
])
def test_outsiders_get_no_reply_in_groups(groups, text):
    assert say(groups, text, 6801) == []


def test_linked_customer_group_is_observed_but_never_auto_reminded(groups):
    add_customer(groups, "OPS-Shop", group_chat_id=GID)
    add_staff(groups, 6802)
    say(groups, "chào", 6803)
    say(groups, "chào", 6802)  # nhân viên không bị ghi nhận
    assert [m.telegram_user_id for m in groups.query(TelegramGroupMember)] == ["6803"]
    assert "u6803" in sync.format_unsynced(groups, bot())
    assert "Chưa có nhóm nào bật" in sync.remind_next(groups, bot(), manual=True)
    card = press(groups, bot(), "sync_admin", 6803)[0]
    assert callbacks(card)[0].startswith("adm_bind:6803:") and "khách duy nhất" in card["text"]


def test_unrelated_group_is_not_observed(groups):
    say(groups, "chào", 6804)
    assert groups.query(TelegramGroupMember).count() == 0


def test_group_menu_card_is_replaced_and_expires(groups):
    connector, deleted = bot(), []
    connector.delete_message = lambda chat, mid: deleted.append((chat, mid)) or True
    agent = TelegramBotAgent(telegram_connector=connector)
    for _ in range(2):
        agent.process_update(groups, {"update_id": time.time_ns(), "message": {
            "message_id": 5, "text": "/menu", "from": {"id": 900},
            "chat": {"id": int(GID), "type": "supergroup", "title": "Nhóm"}}})
    assert deleted == [(GID, 1)]  # thẻ cũ của bot, không phải tin /menu (message_id 5)
    now = datetime.now(timezone.utc)
    assert delete_expired_menus(groups, connector, now + timedelta(seconds=60)) == 0
    assert delete_expired_menus(groups, connector, now + timedelta(minutes=3)) == 1
    assert deleted[-1] == (GID, 2)
    assert groups.query(TelegramGroup).one().menu_message_id is None
