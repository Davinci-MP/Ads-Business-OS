"""Menu theo vai trò: nút /menu, quyền lúc bấm, và menu lệnh của nhân viên."""
from __future__ import annotations

import time

import pytest

from app.connectors.telegram import TelegramBotConnector
from app.services.app_settings import get_telegram_command_menus
from app.services.telegram_bot import TelegramBotAgent
from app.services.telegram_menu import refresh_staff_menus, staff_menu_targets
from tests.test_telegram_binding import callbacks, crm  # noqa: F401
from tests.test_telegram_groups import GID, add_staff, command, groups  # noqa: F401
from tests.test_telegram_ops_batch import add_customer, bot, clean, press  # noqa: F401
from tests.test_telegram_sync import db_clean  # noqa: F401


def menu(db, by, chat_type="private"):
    return command(db, by, chat_type=chat_type, text="/menu")[0]


def tap(db, data, by, chat_type="private"):
    return press(db, bot(), data, by, chat_type=chat_type, chat_id=int(GID) if chat_type != "private" else by)


def test_admin_private_menu_adds_queue_tools(groups):
    data = callbacks(menu(groups, 900)[-1])
    assert "menu_cmd:unsynced" in data and "menu_cmd:next_remind" in data and "staff:alerts" in data
    assert "CHƯA ĐỒNG BỘ" in tap(groups, "menu_cmd:unsynced", 900)[-1]["text"] or \
        "chưa đồng bộ" in tap(groups, "menu_cmd:unsynced", 900)[-1]["text"]


def test_group_menu_only_offers_sync_and_only_to_staff_or_admin(groups):
    add_staff(groups, 6701)
    (card,) = menu(groups, 6701, "supergroup")
    assert callbacks(card) == ["menu_cmd:sync_group"]
    assert callbacks(menu(groups, 900, "supergroup")[-1]) == ["menu_cmd:sync_group"]
    assert menu(groups, 555, "supergroup") == []


def test_active_staff_outside_whitelist_gets_no_data_buttons_and_former_staff_is_a_customer(groups):
    add_staff(groups, 6702)
    add_staff(groups, 6703, "INACTIVE")
    assert callbacks(menu(groups, 6702)[-1]) == ["/myid"]
    former = menu(groups, 6703)[-1]
    assert callbacks(former) == ["/myid"] and "chưa được liên kết" in former["text"]


def test_customer_menu_behaves_like_start(groups):
    add_customer(groups, "OPS-Menu", telegram_chat_id="6704", telegram_username="u")
    assert callbacks(menu(groups, 5551)[-1]) == ["/myid"]


def test_sync_button_in_group_sends_card_to_admin(groups):
    add_staff(groups, 6705)
    sent = tap(groups, "menu_cmd:sync_group", 6705, "supergroup")
    assert sent[0]["chat_id"] == "900" and "YÊU CẦU ĐỒNG BỘ NHÓM" in sent[0]["text"]
    assert all(m["chat_id"] != GID for m in sent)


@pytest.mark.parametrize("data,by,chat_type", [
    ("menu_cmd:unsynced", 6706, "private"),
    ("menu_cmd:next_remind", 6706, "private"),
    ("menu_cmd:unsynced", 900, "supergroup"),
    ("menu_cmd:sync_group", 6707, "supergroup"),  # vừa bị khóa, bấm nút cũ
    ("menu_cmd:khac", 900, "private"),
])
def test_buttons_recheck_permission_and_stay_silent_when_denied(groups, data, by, chat_type):
    add_staff(groups, 6706)
    add_staff(groups, 6707, "INACTIVE")
    assert tap(groups, data, by, chat_type) == []


def test_command_menus_follow_staff_status(groups, monkeypatch):
    add_staff(groups, 6708)
    add_staff(groups, 6709, "INACTIVE")
    assert "sync_group" in [c["command"] for c in get_telegram_command_menus(groups)["staff"]]
    targets, former = staff_menu_targets(groups, {"900", "6709"}, "900")
    assert {"900", "6708"} <= targets and "6709" not in targets and "6709" in former
    calls = []
    monkeypatch.setattr(TelegramBotConnector, "set_chat_commands", lambda self, cid, cmds: calls.append(("set", cid)))
    monkeypatch.setattr(TelegramBotConnector, "delete_my_commands", lambda self, scope=None: calls.append(("del", scope["chat_id"])))
    refresh_staff_menus(groups, bot(), {"6708", "6709", "900", ""})
    assert calls == [("set", "6708"), ("del", 6709)]
