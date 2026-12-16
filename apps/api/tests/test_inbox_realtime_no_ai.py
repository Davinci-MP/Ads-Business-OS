"""D-103: không AI tự trả lời khách; lưu (cả ảnh chat riêng) + đẩy SSE /inbox TRƯỚC mọi việc chậm."""
import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.models.customer import Customer
from app.models.staff import StaffUser
from app.models.telegram import TelegramBotConfig, TelegramMessage
from app.services import inbox as svc
from app.services import inbox_events
from app.services.ai.orchestrator import AIOrchestrator
from app.services.telegram_bot import TelegramBotAgent
from app.services.telegram_group_history import queued_bill_scan_ids

NOW = int(datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc).timestamp())
GROUP, CUST_CHAT, STAFF_CHAT, ADMIN_CHAT = "-100830001", "5001", "7001", "900"


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "telegram_ai_bill_admin_notify", False)
    calls = []
    monkeypatch.setattr(AIOrchestrator, "process_chat", lambda self, **kw: calls.append(kw) or {"reply": "AI TRẢ LỜI"})
    customer = Customer(name="Khach AI", telegram_chat_id=CUST_CHAT, telegram_username="khach_ai",
                        allow_bot_inbox=True, group_chat_id=GROUP)
    db.add(customer)
    db.add(TelegramBotConfig(admin_chat_id=ADMIN_CHAT, is_active=True))
    admin = StaffUser(username="rt-admin", role="ADMIN", password_hash="x", is_active=True)
    db.add(admin)
    db.commit()
    tg = TelegramBotConnector(use_mock=True, admin_chat_id=ADMIN_CHAT, allowed_chat_ids=[ADMIN_CHAT, STAFF_CHAT])
    tg.mock_files = {}
    monkeypatch.setattr("app.services.telegram_bot.get_configured_telegram_connector", lambda _db: tg)
    return SimpleNamespace(db=db, tg=tg, ai_calls=calls, customer=customer, admin=admin,
                           agent=TelegramBotAgent(telegram_connector=tg))


def private(mid, chat=CUST_CHAT, text="", photo=False, uid=None, username="khach_ai"):
    msg = {"message_id": mid, "date": NOW, "chat": {"id": int(chat), "type": "private"},
           "from": {"id": int(uid or chat), "username": username, "first_name": "Khách"}}
    if text:
        msg["caption" if photo else "text"] = text
    if photo:
        msg["photo"] = [{"file_id": "s"}, {"file_id": f"priv-photo-{mid}"}]
    return {"update_id": 40000 + mid, "message": msg}


def group(mid, text="", photo=False, gid=GROUP):
    msg = {"message_id": mid, "date": NOW, "chat": {"id": int(gid), "type": "supergroup", "title": "Nhóm AI"},
           "from": {"id": 5555, "username": "khach_ai", "first_name": "Khách"}}
    if text:
        msg["caption" if photo else "text"] = text
    if photo:
        msg["photo"] = [{"file_id": "s"}, {"file_id": f"grp-photo-{mid}"}]
    return {"update_id": 41000 + mid, "message": msg}


def to_customer(ctx, chat):
    return [m for m in ctx.tg.sent_messages if m["chat_id"] == str(chat)]


def test_private_customer_text_and_photo_stored_without_ai_or_reply(ctx):
    r1 = ctx.agent.process_update(ctx.db, private(1, text="chào shop, giúp mình với"))
    r2 = ctx.agent.process_update(ctx.db, private(2, text="bill đây", photo=True))
    r3 = ctx.agent.process_update(ctx.db, private(3, photo=True))  # ảnh không chú thích
    assert [r["status"] for r in (r1, r2, r3)] == ["recorded"] * 3
    assert ctx.ai_calls == [] and to_customer(ctx, CUST_CHAT) == []
    rows = list(ctx.db.scalars(select(TelegramMessage).where(TelegramMessage.chat_id == CUST_CHAT).order_by(TelegramMessage.id)))
    assert [(r.direction, r.text, r.media_type, r.telegram_file_id) for r in rows] == [
        ("INBOUND", "chào shop, giúp mình với", None, None),
        ("INBOUND", "bill đây", "photo", "priv-photo-2"),
        ("INBOUND", "", "photo", "priv-photo-3"),
    ]
    assert all(r.customer_id == ctx.customer.id and r.telegram_message_id and r.sent_at for r in rows)
    # Telegram giao lại / sửa tin: không tạo dòng mới
    ctx.agent.process_update(ctx.db, private(1, text="chào shop, giúp mình với"))
    assert len(list(ctx.db.scalars(select(TelegramMessage).where(TelegramMessage.chat_id == CUST_CHAT)))) == 3
    # Admin xem được ảnh chat riêng qua inbox
    access = svc.build_access(ctx.db, ctx.admin)
    page = svc.list_messages(ctx.db, access, CUST_CHAT)
    assert [m["has_image"] for m in page["messages"]] == [False, True, True]


def test_unlinked_or_not_allowed_private_text_is_silent_but_stored(ctx):
    res = ctx.agent.process_update(ctx.db, private(9, chat="6001", text="alo", username="la_khach"))
    assert res["tier"] == "inbox_silent" and ctx.ai_calls == [] and to_customer(ctx, "6001") == []
    assert ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == "6001")).customer_id is None
    # khách đã liên kết nhưng chưa bật allow_bot_inbox: cũng im lặng (không câu từ chối), vẫn lưu + phát SSE
    ctx.customer.allow_bot_inbox = False
    ctx.db.commit()
    res = ctx.agent.process_update(ctx.db, private(10, text="cho mình hỏi"))
    assert res["tier"] == "inbox_silent" and to_customer(ctx, CUST_CHAT) == [] and ctx.agent.deferred == []
    assert ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == CUST_CHAT)).text == "cho mình hỏi"
    # lệnh "/" có sẵn vẫn được trả lời
    assert ctx.agent.process_update(ctx.db, private(11, chat="6001", text="/myid", username="la_khach"))["status"] == "processed"


def test_group_free_text_and_photo_never_trigger_ai_or_reply(ctx):
    for upd in (group(1, "cho mình hỏi số dư"), group(2, "ảnh bill", photo=True), group(3, "@bot giúp mình")):
        res = ctx.agent.process_update(ctx.db, upd)
        assert res is None or res.get("status") in {"ignored_group_message", "processed", "ignored"}
    assert ctx.ai_calls == [] and to_customer(ctx, GROUP) == []
    assert ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == GROUP, TelegramMessage.telegram_message_id == 2)).media_type == "photo"


def test_staff_free_text_and_ai_commands_do_not_call_ai(ctx):
    staff_update = private(20, chat=STAFF_CHAT, text="tra cứu giúp mình số dư", username="nv")
    res = ctx.agent.process_update(ctx.db, staff_update)
    assert res["status"] == "ignored" and to_customer(ctx, STAFF_CHAT) == [] and ctx.ai_calls == []
    ai_cmd = ctx.agent.process_update(ctx.db, private(21, chat=STAFF_CHAT, text="/ai số dư", username="nv"))
    assert ai_cmd["reason"] == "ai_admin_private_only" and ctx.ai_calls == []
    in_group = ctx.agent.process_update(ctx.db, {"update_id": 42000, "message": {
        "message_id": 5, "date": NOW, "text": "/ai số dư", "chat": {"id": int(GROUP), "type": "supergroup", "title": "g"},
        "from": {"id": int(ADMIN_CHAT), "username": "boss"}}})
    assert ctx.ai_calls == [] and to_customer(ctx, GROUP) == []
    assert in_group is None or in_group.get("status") != "processed"


def test_admin_private_free_text_still_reaches_copilot(ctx):
    res = ctx.agent.process_update(ctx.db, private(30, chat=ADMIN_CHAT, text="tổng quan hôm nay", username="boss"))
    assert res["status"] == "processed" and len(ctx.ai_calls) == 1 and ctx.ai_calls[0]["role"] == "staff"
    assert to_customer(ctx, ADMIN_CHAT)[-1]["text"] == "AI TRẢ LỜI"


def test_builtin_commands_still_work_for_customer(ctx):
    res = ctx.agent.process_update(ctx.db, private(40, text="/myid"))
    assert res["status"] == "processed" and CUST_CHAT in res["text"] and ctx.ai_calls == []


def test_sse_event_fires_before_slow_forward_and_vision(ctx, monkeypatch):
    """Sự kiện /inbox phải tới subscriber TRƯỚC khi chạy bước chuyển tiếp Telegram chậm; Vision không chạy trong process_update."""
    seen = {}
    holder = {}

    def slow_forward(message, reply_markup=None):
        time.sleep(0.2)  # cho vòng lặp SSE xử lý nếu sự kiện đã được phát
        seen["queued_when_forward_started"] = holder["sub"].queue.qsize()
        return {"ok": True}
    monkeypatch.setattr(ctx.tg, "send_admin_message", slow_forward)
    vision_calls = []
    monkeypatch.setattr("app.services.telegram_bill_ai.GeminiBillVision.analyze", lambda *a, **k: vision_calls.append(1))

    async def scenario():
        sub = inbox_events.broker.subscribe(1, inbox_events.ChatAccess(True))
        holder["sub"] = sub
        try:
            started = time.perf_counter()
            await asyncio.to_thread(ctx.agent.process_update, ctx.db, private(50, text="tin cần báo ngay"))
            events = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
            return events, time.perf_counter() - started
        finally:
            inbox_events.broker.unsubscribe(sub)
    events, _ = asyncio.run(scenario())
    assert seen["queued_when_forward_started"] == 1, "SSE phải được đẩy trước bước chuyển tiếp chậm"
    assert [(e["chat_id"], e["direction"], e["preview"]) for e in events] == [(CUST_CHAT, "INBOUND", "tin cần báo ngay")]  # đúng 1 lần
    # Ảnh nhóm: chỉ xếp hàng quét, AI Vision không chạy trong luồng nhận tin
    upd = group(60, "bill", photo=True)
    ctx.agent.process_update(ctx.db, upd)
    assert vision_calls == [] and queued_bill_scan_ids(ctx.db, upd)


def test_defer_notifications_runs_forward_after_return(ctx, monkeypatch):
    sent = []
    monkeypatch.setattr(ctx.tg, "send_admin_message", lambda message, reply_markup=None: sent.append(message))
    ctx.agent.process_update(ctx.db, private(70, text="chuyển tiếp nền"), True)
    assert sent == [] and len(ctx.agent.deferred) == 1  # webhook trả 200 trước, rồi mới chạy nền
    ctx.agent.run_deferred(ctx.db)
    assert len(sent) == 1 and "chuyển tiếp nền" in sent[0]


def test_stream_event_and_messages_incremental_fetch(ctx):
    ctx.agent.process_update(ctx.db, private(80, text="một"))
    first = svc.list_messages(ctx.db, inbox_events.ChatAccess(True), CUST_CHAT)["messages"]
    ctx.agent.process_update(ctx.db, private(81, text="hai"))
    inc = svc.list_messages(ctx.db, inbox_events.ChatAccess(True), CUST_CHAT, after_id=first[-1]["id"])
    assert [m["text"] for m in inc["messages"]] == ["hai"]
