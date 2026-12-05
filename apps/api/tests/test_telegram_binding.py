"""Admin duyệt yêu cầu đồng bộ: gợi ý, gắn, chọn khách, bỏ qua và các chốt an toàn."""
from __future__ import annotations

import time

import pytest

from app.models.customer import Customer, get_customer_telegram_contacts
from app.models.finance import AuditLog
from app.models.staff import StaffMember
from app.services import telegram_sync as sync
from app.services.task_dispatcher import get_verified_customer
from app.services.telegram_bot import TelegramBotAgent
from tests.test_telegram_ops_batch import GROUP, add_customer, bot, clean, press, watch_group  # noqa: F401
from tests.test_telegram_sync import callbacks, db_clean, see  # noqa: F401


@pytest.fixture()
def crm(db_clean):
    """Chỉ để khách của test này ở trạng thái hoạt động."""
    active = [c.id for c in db_clean.query(Customer).filter(Customer.is_active.is_(True))]
    db_clean.query(Customer).update({"is_active": False})
    db_clean.query(AuditLog).filter(AuditLog.action.like("TELEGRAM_SYNC%")).delete(synchronize_session=False)
    db_clean.commit()
    yield db_clean
    db_clean.rollback()
    db_clean.query(AuditLog).filter(AuditLog.action.like("TELEGRAM_SYNC%")).delete(synchronize_session=False)
    db_clean.query(Customer).filter(Customer.id.in_(active)).update({"is_active": True}, synchronize_session=False)
    db_clean.commit()


def ask(db, user_id):
    """Khách bấm "Gửi cho Admin"; trả về thẻ Admin nhận được."""
    connector = bot()
    return press(db, connector, "sync_admin", user_id)[0]


def admin(db, data, user_id=900):
    """Bấm nút trên thẻ (Telegram thật luôn gửi kèm message_id)."""
    connector = bot()
    TelegramBotAgent(telegram_connector=connector).process_update(db, {
        "update_id": time.time_ns(),
        "callback_query": {"id": "cb", "data": data, "from": {"id": user_id, "username": f"u{user_id}"},
                           "message": {"message_id": 7, "chat": {"id": user_id, "type": "private"}}},
    })
    return connector.sent_messages


def contacts(db, customer):
    db.refresh(customer)
    return [(c["chat_id"], c["username"]) for c in get_customer_telegram_contacts(customer)]


def test_username_match_is_suggested_and_bound_in_one_tap(crm):
    customer = add_customer(crm, "OPS-Declared", telegram_username="u9101")
    card = ask(crm, 9101)
    assert callbacks(card)[0] == f"adm_bind:9101:{customer.id}" and "trùng username" in card["text"]
    done = admin(crm, f"adm_bind:9101:{customer.id}")[-1]
    assert done["method"] == "editMessageText" and done["reply_markup"] == {"inline_keyboard": []}
    assert contacts(crm, customer) == [("9101", "u9101")]
    assert get_verified_customer(crm, "9101", "u9101").id == customer.id
    assert crm.query(AuditLog).filter_by(action="TELEGRAM_SYNC_BOUND").count() == 1


def test_no_suggestion_when_username_belongs_to_another_chat_id_or_is_ambiguous(crm):
    add_customer(crm, "OPS-Taken", telegram_chat_id="1", telegram_username="u9102")
    assert [c.split(":")[0] for c in callbacks(ask(crm, 9102))] == ["adm_pick", "adm_ignore"]
    add_customer(crm, "OPS-Two", group_chat_id=GROUP)
    add_customer(crm, "OPS-Three", group_chat_id=GROUP)
    watch_group(crm)
    see(crm, (9103, "Ai", "u9103"))
    assert len(callbacks(ask(crm, 9103))) == 2


def test_only_unlinked_customer_of_the_group_is_suggested(crm):
    customer = add_customer(crm, "OPS-GroupOwner", group_chat_id=GROUP)
    watch_group(crm)
    see(crm, (9104, "Ai", "u9104"))
    assert callbacks(ask(crm, 9104))[0] == f"adm_bind:9104:{customer.id}"


def test_picker_lists_unlinked_customers_five_per_page(crm):
    for index in range(7):
        add_customer(crm, f"OPS-P{index}")
    add_customer(crm, "OPS-P9-linked", telegram_chat_id="5")
    ask(crm, 9105)
    first = admin(crm, "adm_pick:9105:0")[-1]
    assert first["method"] == "editMessageReplyMarkup"
    assert sum(c.startswith("adm_bind:") for c in callbacks(first)) == 5 and "adm_pick:9105:1" in callbacks(first)
    second = admin(crm, "adm_pick:9105:1")[-1]
    assert sum(c.startswith("adm_bind:") for c in callbacks(second)) == 2 and "adm_pick:9105:0" in callbacks(second)


def test_existing_primary_contact_is_kept_and_new_one_added_as_extra(crm):
    customer = add_customer(crm, "OPS-HasOne", telegram_chat_id="5", telegram_username="chinh")
    ask(crm, 9106)
    assert "liên hệ phụ" in admin(crm, f"adm_bind:9106:{customer.id}")[-1]["text"]
    assert contacts(crm, customer) == [("5", "chinh"), ("9106", "u9106")]


def test_binding_refuses_second_customer_staff_and_users_who_never_asked(crm):
    first, second = add_customer(crm, "OPS-First"), add_customer(crm, "OPS-Second")
    assert "chưa gửi yêu cầu" in admin(crm, f"adm_bind:9107:{first.id}")[-1]["text"]
    ask(crm, 9107)
    admin(crm, f"adm_bind:9107:{first.id}")
    assert "đã gắn cho khách" in admin(crm, f"adm_bind:9107:{second.id}")[-1]["text"]
    ask(crm, 9108)
    crm.add(StaffMember(name="OPS-Staff9108", telegram_chat_id="9108", status="ACTIVE"))
    crm.commit()
    assert "nhân viên" in admin(crm, f"adm_bind:9108:{second.id}")[-1]["text"]
    assert contacts(crm, second) == []


@pytest.mark.parametrize("data", ["adm_bind:9109:{id}", "adm_pick:9109:0", "adm_ignore:9109"])
def test_only_admin_may_press_admin_buttons(crm, data):
    customer = add_customer(crm, "OPS-Guard")
    ask(crm, 9109)
    reply = admin(crm, data.format(id=customer.id), user_id=9109)  # chính khách tự gắn mình
    assert len(reply) == 1 and "Chỉ Admin" in reply[0]["text"]
    assert contacts(crm, customer) == []
    assert crm.query(AuditLog).filter_by(action="TELEGRAM_SYNC_IGNORED").count() == 0


def test_ignore_removes_buttons_and_keeps_user_out_of_the_queue(crm):
    watch_group(crm)
    see(crm, (9110, "Ai", "u9110"))
    done = admin(crm, "adm_ignore:9110")[-1]
    assert "ĐÃ BỎ QUA" in done["text"] and done["reply_markup"] == {"inline_keyboard": []}
    assert sync.unsynced_members(crm, bot(), [GROUP]) == []


def test_malformed_button_data_is_rejected(crm):
    assert "không hợp lệ" in admin(crm, "adm_bind:abc:1")[-1]["text"]
