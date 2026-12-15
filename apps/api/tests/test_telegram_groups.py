"""Bot vào/rời nhóm, đổi tên nhóm, và Admin gắn nhóm vào khách hàng."""
from __future__ import annotations

import time

import pytest

from app.models.finance import AuditLog
from app.models.staff import StaffMember
from app.models.team import Team
from app.models.telegram import TelegramGroup
from app.services import telegram_group_watch as watch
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
    assert [c.split(":")[0] for c in callbacks(card)] == ["grp_pick", "grp_shared", "grp_ignore"]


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


def command(db, by, chat_type="supergroup", text="/sync_group@adsbusinessos_bot", update_id=None, title="Nhóm OPS-Shop"):
    connector, deleted = bot(), []
    connector.delete_message = lambda chat, mid: deleted.append((chat, mid)) or True
    chat_id = int(GID) if chat_type != "private" else by
    TelegramBotAgent(telegram_connector=connector).process_update(db, {
        "update_id": update_id or time.time_ns(),
        "message": {"message_id": 33, "text": text, "from": {"id": by, "first_name": "An"},
                    "chat": {"id": chat_id, "type": chat_type, "title": title}}})
    return connector.sent_messages, deleted


def add_staff(db, user_id, status="ACTIVE"):
    db.add(StaffMember(name=f"OPS-S{user_id}", telegram_chat_id=str(user_id), status=status))
    db.commit()


def test_sync_group_by_staff_sends_card_keeps_the_command_and_stays_out_of_the_group(groups):
    customer = add_customer(groups, "OPS-Shop")
    add_staff(groups, 6601)
    membership(groups, title="x")
    admin(groups, f"grp_ignore:{GID}")  # lệnh phải bỏ được trạng thái "bỏ qua"
    sent, deleted = command(groups, 6601, update_id=424242)
    assert [m["chat_id"] for m in sent] == ["900", "6601"] and deleted == []
    assert callbacks(sent[0])[0] == f"grp_bind:{GID}:{customer.id}" and "Người gõ lệnh" in sent[0]["text"]
    assert groups.query(TelegramGroup).one().is_ignored is False
    assert command(groups, 6601, update_id=424242)[0] == []  # webhook gửi lại


@pytest.mark.parametrize("status", [None, "INACTIVE"])
def test_sync_group_is_silent_for_outsiders_and_former_staff(groups, status):
    if status:
        add_staff(groups, 6602, status)
    sent, deleted = command(groups, 6602)
    assert sent == [] and deleted == []
    # D-099: nhóm lạ được ghi nhận thụ động nhưng người ngoài không tạo được thẻ duyệt/liên kết.
    assert all(g.card_message_id is None and g.menu_message_id is None for g in groups.query(TelegramGroup).all())
    if status:  # người đã nghỉ thêm bot cũng không có gợi ý một chạm
        # Telegram luôn gửi sự kiện thêm bot trước tin nhắn; xoá dòng ghi thụ động để dựng đúng thứ tự đó.
        groups.query(TelegramGroup).delete()
        groups.commit()
        add_customer(groups, "OPS-Shop")
        (card,) = membership(groups, by=6602)
        assert "không phải Admin/nhân viên" in card["text"]


def test_sync_group_reports_existing_link_privately_and_refreshes_title(groups):
    customer = add_customer(groups, "OPS-Shop", group_chat_id=GID)
    membership(groups, title="Tên cũ")
    sent, _ = command(groups, 900, title="Tên mới")
    (reply,) = sent
    assert reply["chat_id"] == "900" and "đã được gắn sẵn" in reply["text"] and customer.name in reply["text"]
    assert groups.query(TelegramGroup).one().title == "Tên mới"


def test_sync_group_refuses_team_group_and_private_chat(groups):
    groups.add(Team(name="OPS-Team", group_chat_id=GID, is_active=True))
    groups.commit()
    (reply,) = command(groups, 900)[0]
    assert "Team OPS-Team" in reply["text"] and "reply_markup" not in reply
    assert "chỉ dùng bên trong nhóm" in command(groups, 900, chat_type="private")[0][-1]["text"]


def test_shared_group_is_watched_with_reminders_and_undo_removes_it(groups):
    watch_group(groups, auto_remind=False, group="-1007770009")  # nhóm có sẵn phải được giữ nguyên
    membership(groups)
    done = admin(groups, f"grp_shared:{GID}")[-1]
    assert "NHÓM CHUNG" in done["text"] and callbacks(done) == [f"grp_reset:{GID}"]
    config = {g["group_chat_id"]: g["auto_remind"] for g in watch.get_config(groups)}
    assert config == {"-1007770009": False, GID: True}
    assert bound_customer(groups, GID) is None
    # Nhóm chung không thể gắn khách khi chưa hoàn tác.
    customer = add_customer(groups, "OPS-Shop")
    assert "nhóm công ty" in admin(groups, f"grp_bind:{GID}:{customer.id}")[-1]["text"]
    admin(groups, f"grp_reset:{GID}")
    assert [g["group_chat_id"] for g in watch.get_config(groups)] == ["-1007770009"]


def test_shared_mode_refuses_linked_group_and_non_admin(groups):
    customer = add_customer(groups, "OPS-Shop")
    membership(groups)
    assert "Chỉ Admin" in admin(groups, f"grp_shared:{GID}", user_id=555)[-1]["text"]
    admin(groups, f"grp_bind:{GID}:{customer.id}")
    assert "đang gắn cho khách" in admin(groups, f"grp_shared:{GID}")[-1]["text"]
    assert watch.get_config(groups) == []
    assert bound_customer(groups, GID).id == customer.id
