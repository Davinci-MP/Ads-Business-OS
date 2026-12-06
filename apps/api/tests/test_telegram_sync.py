"""Đồng bộ Telegram ID: nút gửi Admin, chào người mới, nhắc lần lượt, tự xoá tin."""
from __future__ import annotations

import time
from datetime import timedelta

import pytest

from app.connectors.telegram import TelegramAPIError
from app.models.finance import AuditLog
from app.models.telegram import TelegramGroupMember
from app.services import telegram_group_watch as watch
from app.services import telegram_sync as sync
from app.services.telegram_bot import TelegramBotAgent
from tests.test_telegram_ops_batch import (  # noqa: F401 - `clean` là fixture
    GROUP,
    NIGHT_VN,
    NOON_VN,
    add_customer,
    bot,
    clean,
    group_message,
    press,
    watch_group,
)


@pytest.fixture()
def db_clean(clean):
    def wipe():
        clean.rollback()
        clean.query(AuditLog).filter(AuditLog.action == "TELEGRAM_SYNC_REQUEST").delete()
        clean.commit()

    wipe()
    yield clean
    wipe()


def see(db, *users):
    agent = TelegramBotAgent(telegram_connector=bot())
    for user_id, name, username in users:
        agent.process_update(db, group_message(user_id, name, username))


def no_dm(connector, monkeypatch):
    """Người chưa /start bot: Telegram từ chối tin nhắn riêng."""
    original = connector.send_message

    def send(chat_id, text, **kwargs):
        if not str(chat_id).startswith("-") and str(chat_id) != "900":
            raise TelegramAPIError("HTTP 403")
        return original(chat_id, text, **kwargs)

    monkeypatch.setattr(connector, "send_message", send)


def private(db, connector, text, user_id, username="khach_x"):
    TelegramBotAgent(telegram_connector=connector).process_update(db, {"update_id": time.time_ns(), "message": {
        "chat": {"id": user_id, "type": "private"}, "text": text,
        "from": {"id": user_id, "first_name": "Khach", "username": username}}})
    return connector.sent_messages


def callbacks(message):
    return [b.get("callback_data") for row in message["reply_markup"]["inline_keyboard"] for b in row]


def join(db, connector, user_id, username=None, old="left"):
    user = {"id": user_id, "first_name": "Tom <&> _x", "username": username}
    TelegramBotAgent(telegram_connector=connector).process_update(db, {"update_id": time.time_ns(), "chat_member": {
        "chat": {"id": int(GROUP), "type": "supergroup"}, "from": user,
        "old_chat_member": {"status": old, "user": user},
        "new_chat_member": {"status": "member", "user": user}}})


@pytest.mark.parametrize("text", ["/myid", "/start sync"])
def test_unlinked_user_gets_card_with_sync_button(db_clean, text):
    message = private(db_clean, bot(), text, 8101)[-1]
    assert "<code>8101</code>" in message["text"] and callbacks(message) == ["sync_admin"]


def test_sync_button_tells_admin_once_and_removes_user_from_queue(db_clean):
    watch_group(db_clean)
    see(db_clean, (8102, "Khach", "kh_a"))
    connector = bot()
    sent = press(db_clean, connector, "sync_admin", 8102)
    assert [m["chat_id"] for m in sent] == ["900", "8102"]
    assert "8102" in sent[0]["text"] and "Nhóm Demo" in sent[0]["text"]
    assert "đã gửi yêu cầu" in press(db_clean, connector, "sync_admin", 8102)[-1]["text"]
    assert sum(m["chat_id"] == "900" for m in connector.sent_messages) == 1
    assert sync.unsynced_members(db_clean, connector, [GROUP]) == []


def test_sync_button_is_ignored_outside_own_private_chat(db_clean):
    connector = bot()
    assert press(db_clean, connector, "sync_admin", 8103, chat_type="group", chat_id=int(GROUP)) == []
    assert press(db_clean, connector, "sync_admin", 8103, chat_id=8999) == []


def test_failed_admin_delivery_can_be_retried(db_clean, monkeypatch):
    connector = bot()

    def down(*_args, **_kwargs):
        raise TelegramAPIError("x")

    monkeypatch.setattr(connector, "send_admin_message", down)
    assert "Chưa gửi được" in press(db_clean, connector, "sync_admin", 8104)[-1]["text"]
    assert db_clean.query(AuditLog).filter_by(action="TELEGRAM_SYNC_REQUEST").count() == 0


def test_queue_reminds_one_person_per_15_minutes_in_active_hours(db_clean):
    watch_group(db_clean)
    add_customer(db_clean, "OPS-Linked", telegram_chat_id="22", telegram_username="linked_user")
    see(db_clean, (11, "A", "a_1"), (22, "Linked", "linked_user"), (900, "Admin", "ad"), (33, "B", None))
    connector = bot()
    assert "Ngoài khung giờ" in sync.run_sync_reminder(db_clean, connector=connector, now=NIGHT_VN)
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN)
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN + timedelta(minutes=14))
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN + timedelta(minutes=15))
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN + timedelta(minutes=30))
    assert [m["chat_id"] for m in connector.sent_messages] == ["11", "33"]
    assert callbacks(connector.sent_messages[0]) == ["sync_admin"]
    # Sau 24 giờ quay lại người bị nhắc lâu nhất.
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN + timedelta(hours=24))
    assert connector.sent_messages[-1]["chat_id"] == "11"


def test_group_fallback_is_silent_escaped_deeplinked_and_deleted(db_clean, monkeypatch):
    watch_group(db_clean)
    see(db_clean, (44, "Tom <&> _x", None))
    connector = bot()
    no_dm(connector, monkeypatch)
    deleted = []
    monkeypatch.setattr(connector, "delete_message", lambda chat, mid: deleted.append((chat, mid)) or True)
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN)
    (message,) = connector.sent_messages
    assert message["chat_id"] == GROUP and message["disable_notification"] is True
    assert '<a href="tg://user?id=44">Tom &lt;&amp;&gt; _x</a>' in message["text"]
    assert message["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://t.me/adsbusinessos_bot?start=sync"
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN + timedelta(seconds=30))
    assert deleted == []  # chưa tới 1 phút
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN + timedelta(seconds=90))
    assert deleted == [(GROUP, 1)]  # quá 1 phút -> tự xoá
    assert db_clean.query(TelegramGroupMember).one().reminder_message_id is None


def test_group_reminder_is_queued_and_auto_deletes_after_one_minute(db_clean, monkeypatch):
    """Tin nhắc nhóm được ghi vào hàng đợi xoá bền vững (DB) và tự xoá sau 1 phút,
    kể cả khi tiến trình/connector bị thay mới (mô phỏng Railway restart)."""
    from app.models.telegram import TelegramPendingDeletion

    watch_group(db_clean)
    see(db_clean, (46, "Khach Sau", None))
    connector = bot()
    no_dm(connector, monkeypatch)
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN)

    pending = db_clean.query(TelegramPendingDeletion).one()
    assert (pending.chat_id, pending.message_id, pending.telegram_user_id) == (GROUP, 1, "46")
    assert pending.delete_at == NOON_VN + timedelta(minutes=1)

    # "Railway restart": tiến trình/connector mới, hàng đợi vẫn nằm trong DB nên vẫn xoá được.
    fresh = bot()
    deleted = []
    monkeypatch.setattr(fresh, "delete_message", lambda chat, mid: deleted.append((chat, mid)) or True)
    assert sync.delete_due_reminders(db_clean, fresh, NOON_VN + timedelta(seconds=30)) == 0
    assert deleted == []
    assert sync.delete_due_reminders(db_clean, fresh, NOON_VN + timedelta(seconds=61)) == 1
    assert deleted == [(GROUP, 1)]
    assert db_clean.query(TelegramPendingDeletion).count() == 0
    assert db_clean.query(TelegramGroupMember).one().reminder_message_id is None


def test_reminder_deleted_immediately_when_user_syncs(db_clean, monkeypatch):
    """Khách đồng bộ xong ở chat riêng (bấm Gửi cho Admin) -> xoá NGAY tin nhắc của họ trong nhóm,
    tuyệt đối không đụng tin nhắc của khách khác."""
    from app.models.telegram import TelegramPendingDeletion

    connector = bot()
    # Hai tin nhắc của BOT trong nhóm đang chờ xoá (đã lưu bền vững trong DB).
    db_clean.add_all([
        TelegramPendingDeletion(chat_id=GROUP, message_id=71, telegram_user_id="47",
                                delete_at=NOON_VN + timedelta(minutes=1)),
        TelegramPendingDeletion(chat_id=GROUP, message_id=72, telegram_user_id="48",
                                delete_at=NOON_VN + timedelta(minutes=1)),
    ])
    db_clean.commit()

    deleted = []
    monkeypatch.setattr(connector, "delete_message", lambda chat, mid: deleted.append((chat, mid)) or True)

    press(db_clean, connector, "sync_admin", 47)  # khách 47 đồng bộ xong ở chat riêng

    assert deleted == [(GROUP, 71)]  # chỉ xoá tin nhắc của chính khách 47
    remaining = {p.telegram_user_id for p in db_clean.query(TelegramPendingDeletion).all()}
    assert remaining == {"48"}  # tin nhắc của khách khác còn nguyên


def test_undeliverable_member_does_not_block_the_queue(db_clean, monkeypatch):
    watch_group(db_clean)
    see(db_clean, (51, "A", "a_a"), (52, "B", "b_b"))
    connector = bot()
    attempts = []

    def fail(chat_id, text, **_kwargs):
        attempts.append((str(chat_id), "a_a" in text or str(chat_id) == "51"))
        raise TelegramAPIError("x")

    monkeypatch.setattr(connector, "send_message", fail)
    sync.remind_next(db_clean, connector, now=NOON_VN)
    sync.remind_next(db_clean, connector, now=NOON_VN + timedelta(minutes=15))
    assert [chat for chat, _ in attempts] == ["51", GROUP, "52", GROUP]


def test_nothing_is_sent_when_auto_remind_is_off(db_clean):
    watch_group(db_clean, auto_remind=False)
    see(db_clean, (61, "A", "a_1"))
    connector = bot()
    sync.run_sync_reminder(db_clean, connector=connector, now=NOON_VN)
    join(db_clean, connector, 62, "new_one")
    assert connector.sent_messages == []
    # Danh sách vẫn xem được để admin kiểm tra trước khi bật.
    assert watch.run_group_watch(db_clean, connector=connector, now=NOON_VN)["groups"][0]["need_linking"] == ["@a_1", "@new_one"]


def test_new_member_is_welcomed_once(db_clean):
    watch_group(db_clean)
    connector = bot()
    join(db_clean, connector, 71, "moi_vao")
    join(db_clean, connector, 71, "moi_vao")  # webhook gửi lại
    join(db_clean, connector, 72, "doi_quyen", old="administrator")  # không phải người mới vào
    (welcome,) = connector.sent_messages
    assert "Chào mừng @moi_vao" in welcome["text"] and welcome["disable_notification"] is True


def test_admin_commands_list_and_remind(db_clean):
    watch_group(db_clean)
    see(db_clean, (81, "An", "an_x"))
    connector = bot()
    assert "an_x" in private(db_clean, connector, "/unsynced", 900, "boss")[-1]["text"]
    private(db_clean, connector, "/next_remind", 900, "boss")
    assert [m["chat_id"] for m in connector.sent_messages[-2:]] == ["81", "900"]
    stranger = private(db_clean, bot(), "/unsynced", 8105)[-1]["text"]
    assert "Từ chối truy cập" in stranger and "an_x" not in stranger
