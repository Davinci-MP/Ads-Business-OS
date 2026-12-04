"""Bot vào/rời nhóm, đổi tên nhóm, và Admin gắn nhóm vào khách hàng."""
from __future__ import annotations

import time

import pytest

from app.models.finance import AuditLog
from app.models.team import Team
from app.models.telegram import TelegramGroup
from app.services.telegram_bm_shares import bound_customer
from app.services.telegram_bot import TelegramBotAgent
from tests.test_telegram_binding import admin, callbacks, crm  # noqa: F401
from tests.test_telegram_ops_batch import add_customer, bot, clean, watch_group  # noqa: F401
from tests.test_telegram_sync import db_clean  # noqa: F401

GID = "-1007770001"


@pytest.fixture()
def groups(crm):
    def wipe():
        crm.rollback()
        crm.query(TelegramGroup).delete()
        crm.query(Team).filter(Team.name.like("OPS-%")).delete(synchronize_session=False)
        crm.query(AuditLog).filter(AuditLog.action.like("TELEGRAM_GROUP%")).delete(synchronize_session=False)
        crm.commit()

    wipe()
    yield crm
    wipe()


def send(db, update):
    connector = bot()
    TelegramBotAgent(telegram_connector=connector).process_update(db, {"update_id": time.time_ns(), **update})
    return connector.sent_messages


def membership(db, old="left", new="member", title="Nhóm OPS-Shop Ads", by=900, gid=GID):
    return send(db, {"my_chat_member": {
        "chat": {"id": int(gid), "type": "supergroup", "title": title},
        "from": {"id": by, "first_name": "Nguoi <b>", "username": "them_bot"},
        "old_chat_member": {"status": old}, "new_chat_member": {"status": new}}})


def rename(db, title):
    return send(db, {"message": {"chat": {"id": int(GID), "type": "supergroup", "title": title},
                                 "from": {"id": 5}, "new_chat_title": title}})


def test_admin_added_group_gets_a_card_with_suggestion_once(groups):
    customer = add_customer(groups, "OPS-Shop")
    (card,) = membership(groups)
    assert card["chat_id"] == "900" and callbacks(card)[0] == f"grp_bind:{GID}:{customer.id}"
    assert "Nguoi &lt;b&gt; @them_bot" in card["text"]
    assert membership(groups) == []  # webhook gửi lại
    assert membership(groups, old="member", new="administrator") == []


def test_outsider_added_group_never_gets_a_one_tap_suggestion(groups):
    add_customer(groups, "OPS-Shop")
    (card,) = membership(groups, by=555)
    assert "không phải Admin/nhân viên" in card["text"]
    assert [c.split(":")[0] for c in callbacks(card)] == ["grp_pick", "grp_ignore"]


def test_bind_then_undo(groups):
    customer = add_customer(groups, "OPS-Shop")
    membership(groups)
    done = admin(groups, f"grp_bind:{GID}:{customer.id}")[-1]
    assert callbacks(done) == [f"grp_reset:{GID}"]
    assert bound_customer(groups, GID).id == customer.id
    undone = admin(groups, f"grp_reset:{GID}")[-1]
    assert f"grp_pick:{GID}:0" in callbacks(undone)
    assert bound_customer(groups, GID) is None


def test_bind_refuses_taken_group_busy_customer_team_group_and_company_group(groups):
    first, second = add_customer(groups, "OPS-A1"), add_customer(groups, "OPS-B1")
    membership(groups, title="x")
    admin(groups, f"grp_bind:{GID}:{first.id}")
    assert "đã gắn cho khách" in admin(groups, f"grp_bind:{GID}:{second.id}")[-1]["text"]
    membership(groups, title="y", gid="-1007770002")
    assert "đang gắn nhóm khác" in admin(groups, f"grp_bind:-1007770002:{first.id}")[-1]["text"]
    groups.add(Team(name="OPS-Team", group_chat_id="-1007770002", is_active=True))
    groups.commit()
    assert "nhóm của Team" in admin(groups, f"grp_bind:-1007770002:{second.id}")[-1]["text"]
    membership(groups, title="z", gid="-1007770003")
    watch_group(groups, group="-1007770003")
    assert "nhóm công ty" in admin(groups, f"grp_bind:-1007770003:{second.id}")[-1]["text"]
    groups.refresh(second)
    assert second.group_chat_id is None


def test_only_admin_may_bind_a_group(groups):
    customer = add_customer(groups, "OPS-Shop")
    membership(groups)
    assert "Chỉ Admin" in admin(groups, f"grp_bind:{GID}:{customer.id}", user_id=555)[-1]["text"]
    groups.refresh(customer)
    assert customer.group_chat_id is None


def test_ignored_group_is_not_asked_again(groups):
    membership(groups)
    admin(groups, f"grp_ignore:{GID}")
    membership(groups, old="member", new="left")
    assert membership(groups) == []


def test_removal_is_reported_once_and_blocks_binding(groups):
    customer = add_customer(groups, "OPS-Shop")
    membership(groups)
    (alert,) = membership(groups, old="member", new="kicked")
    assert "BỊ XÓA KHỎI NHÓM" in alert["text"]
    assert membership(groups, old="member", new="kicked") == []
    assert "không còn trong nhóm" in admin(groups, f"grp_bind:{GID}:{customer.id}")[-1]["text"]


def test_rename_updates_title_and_tells_admin(groups):
    membership(groups, title="Cũ")
    (notice,) = rename(groups, "Mới")
    assert "Cũ" in notice["text"] and "Mới" in notice["text"] and "Chưa gắn khách" in notice["text"]
    assert groups.query(TelegramGroup).one().title == "Mới"
    assert rename(groups, "Mới") == []
