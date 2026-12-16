"""D-102: Live Chat 2 chiều (/inbox): phạm vi Staff, gửi OUTBOUND, đã đọc, SSE/pubsub."""
import asyncio
import base64
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from app.api.v1 import inbox as inbox_api
from app.api.v1.inbox import router as inbox_router
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector
from app.core.config import settings
from app.core.security import authorize_staff_route, create_access_token
from app.db import get_db
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.staff import StaffMember, StaffUser, StaffAuditLog
from app.models.telegram import TelegramGroup, TelegramMessage
from app.services import inbox as svc
from app.services import inbox_events
from app.services.telegram_bot import TelegramBotAgent

NOW = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)
MINE, THEIRS, PRIV_MINE, PRIV_OTHER = "-100820001", "-100820002", "888", "999"
PNG = b"\x89PNG\r\n\x1a\n" + b"fixture"


def group_update(mid, gid, text="xin chào", sender=555):
    return {"update_id": 7000 + mid, "message": {
        "message_id": mid, "date": int(NOW.timestamp()), "text": text,
        "chat": {"id": int(gid), "type": "supergroup", "title": f"Nhóm {gid}"},
        "from": {"id": sender, "first_name": "Khách", "username": f"u{sender}"}}}


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "inbox-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "local")
    admin = StaffUser(username="in-admin", full_name="Admin A", role="ADMIN", password_hash="x", is_active=True)
    staff = StaffUser(username="in-staff", full_name="Nhân viên B", role="STAFF_OPS", password_hash="x", is_active=True, permissions=["can_send_telegram"])
    nosend = StaffUser(username="in-nosend", role="STAFF_SUPPORT", password_hash="x", is_active=True, permissions=[])
    db.add_all([admin, staff, nosend])
    db.flush()
    mine = Customer(name="Allowed", telegram_chat_id=PRIV_MINE, group_chat_id=MINE)
    other = Customer(name="Other", telegram_chat_id=PRIV_OTHER, group_chat_id=THEIRS)
    db.add_all([mine, other])
    db.flush()
    staff.assigned_customer_ids = [mine.id]
    db.commit()
    connector = TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900"])
    connector.mock_files = {"fid-1": PNG}
    app = FastAPI()
    app.include_router(inbox_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(inbox_api, "get_configured_telegram_connector", lambda _db: connector)
    monkeypatch.setattr("app.services.telegram_bot.get_configured_telegram_connector", lambda _db: connector)
    return SimpleNamespace(
        db=db, admin=admin, staff=staff, nosend=nosend, mine=mine, other=other, connector=connector,
        agent=TelegramBotAgent(telegram_connector=connector), client=TestClient(app),
        auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def ingest(ctx, update):
    ctx.agent.process_update(ctx.db, update)


def seed(ctx):
    ingest(ctx, group_update(1, MINE, "tin nhóm của tôi"))
    ingest(ctx, group_update(2, THEIRS, "tin nhóm khác"))
    ctx.db.add(TelegramMessage(chat_id=PRIV_OTHER, customer_id=ctx.other.id, direction="INBOUND", text="riêng khác"))
    ctx.db.add(TelegramMessage(chat_id=PRIV_MINE, customer_id=ctx.mine.id, direction="INBOUND", text="riêng của tôi"))
    ctx.db.commit()


def test_staff_list_is_scoped_and_admin_sees_all(ctx):
    seed(ctx)
    resp = ctx.client.get("/api/v1/inbox/conversations", headers=ctx.auth(ctx.staff)); staff = resp.json()
    assert {i["chat_id"] for i in staff["items"]} == {MINE, PRIV_MINE}
    admin = ctx.client.get("/api/v1/inbox/conversations", headers=ctx.auth(ctx.admin)).json()
    assert {i["chat_id"] for i in admin["items"]} == {MINE, THEIRS, PRIV_MINE, PRIV_OTHER}
    item = next(i for i in admin["items"] if i["chat_id"] == PRIV_MINE)
    assert item["customer_name"] == "Allowed" and item["unread_count"] == 1 and item["status"] == "AWAITING_REPLY"
    only = ctx.client.get("/api/v1/inbox/conversations?unread_only=true&q=riêng", headers=ctx.auth(ctx.staff)).json()
    assert [i["chat_id"] for i in only["items"]] == [PRIV_MINE]


def test_staff_out_of_scope_gets_403_everywhere(ctx):
    seed(ctx)
    h = ctx.auth(ctx.staff)
    for chat in (THEIRS, PRIV_OTHER):
        assert ctx.client.get(f"/api/v1/inbox/conversations/{chat}/messages", headers=h).status_code == 403
        assert ctx.client.get(f"/api/v1/inbox/conversations/{chat}", headers=h).status_code == 403
        assert ctx.client.post(f"/api/v1/inbox/conversations/{chat}/messages", headers=h, json={"text": "hi"}).status_code == 403
        assert ctx.client.post(f"/api/v1/inbox/conversations/{chat}/read", headers=h).status_code == 403
    assert ctx.connector.sent_messages == []
    other_row = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == THEIRS))
    assert ctx.client.get(f"/api/v1/inbox/messages/{other_row.id}/image", headers=h).status_code == 403
    # Không có can_send_telegram: bị chặn cả khi chat nằm trong phạm vi
    ctx.nosend.assigned_customer_ids = [ctx.mine.id]
    ctx.db.commit()
    assert ctx.client.get("/api/v1/inbox/conversations", headers=ctx.auth(ctx.nosend)).status_code == 403
    assert ctx.client.get("/api/v1/inbox/conversations").status_code == 401


def test_send_saves_outbound_with_sender_and_audit(ctx):
    seed(ctx)
    r = ctx.client.post(f"/api/v1/inbox/conversations/{PRIV_MINE}/messages", headers=ctx.auth(ctx.staff),
                        json={"text": "Chào <b>anh</b>"})
    assert r.status_code == 200, r.text
    row = ctx.db.get(TelegramMessage, r.json()["id"])
    assert (row.direction, row.sent_by_user_id, row.status, row.text) == ("OUTBOUND", ctx.staff.id, "SENT", "Chào <b>anh</b>")
    assert row.customer_id == ctx.mine.id and row.telegram_message_id is not None
    assert ctx.connector.sent_messages[-1]["text"] == "Chào &lt;b&gt;anh&lt;/b&gt;"
    assert ctx.db.scalar(select(AuditLog).where(AuditLog.action == "INBOX_SEND", AuditLog.entity_id == PRIV_MINE))
    assert ctx.db.scalar(select(StaffAuditLog).where(StaffAuditLog.action_type == "INBOX_SEND"))
    msgs = ctx.client.get(f"/api/v1/inbox/conversations/{PRIV_MINE}/messages", headers=ctx.auth(ctx.staff)).json()["messages"]
    out = next(m for m in msgs if m["direction"] == "OUTBOUND")
    assert out["sender_name"] == "Nhân viên B" and out["sender_kind"] == "staff"
    assert all(m["is_read"] for m in msgs)  # trả lời = đã xử lý tin khách


def test_send_reply_to_and_validation(ctx):
    seed(ctx)
    h = ctx.auth(ctx.staff)
    inbound = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == MINE))
    r = ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/messages", headers=h,
                        json={"text": "ok", "reply_to_message_id": inbound.id})
    assert r.status_code == 200
    assert ctx.connector.sent_messages[-1]["reply_to_message_id"] == inbound.telegram_message_id
    msgs = ctx.client.get(f"/api/v1/inbox/conversations/{MINE}/messages", headers=h).json()["messages"]
    assert msgs[-1]["reply_to"]["text"] == "tin nhóm của tôi"
    foreign = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == THEIRS))
    assert ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/messages", headers=h,
                           json={"text": "x", "reply_to_message_id": foreign.id}).status_code == 422
    assert ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/messages", headers=h, json={"text": "  "}).status_code == 422


def test_send_image_and_reject_gif(ctx):
    seed(ctx)
    h = ctx.auth(ctx.staff)
    ok = ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/messages", headers=h,
                         json={"text": "ảnh", "image_base64": base64.b64encode(PNG).decode(), "image_mime": "image/png"})
    assert ok.status_code == 200, ok.text
    row = ctx.db.get(TelegramMessage, ok.json()["id"])
    assert row.media_type == "photo" and row.sent_by_user_id == ctx.staff.id
    gif = base64.b64encode(b"GIF89a" + b"x" * 10).decode()
    assert ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/messages", headers=h,
                           json={"image_base64": gif}).status_code == 422
    assert ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/messages", headers=h,
                           json={"image_base64": "@@@"}).status_code == 422


def test_failed_send_is_stored_as_failed(ctx, monkeypatch):
    seed(ctx)

    def boom(*a, **k):
        raise TelegramAPIError("Telegram từ chối")
    monkeypatch.setattr(ctx.connector, "send_message", boom)
    r = ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/messages", headers=ctx.auth(ctx.staff), json={"text": "hi"})
    assert r.status_code == 502
    row = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == MINE, TelegramMessage.direction == "OUTBOUND"))
    assert (row.status, row.send_error, row.sent_by_user_id) == ("FAILED", "Telegram từ chối", ctx.staff.id)
    assert ctx.db.scalar(select(AuditLog).where(AuditLog.action == "INBOX_SEND_FAILED"))
    # tin khách chưa bị đánh dấu đã đọc khi gửi lỗi
    assert ctx.client.get("/api/v1/inbox/unread-count", headers=ctx.auth(ctx.staff)).json()["unread_messages"] == 2


def test_mark_read_and_unread_count(ctx):
    seed(ctx)
    h = ctx.auth(ctx.staff)
    assert ctx.client.get("/api/v1/inbox/unread-count", headers=h).json() == {"unread_messages": 2, "unread_conversations": 2}
    assert ctx.client.get("/api/v1/inbox/unread-count", headers=ctx.auth(ctx.admin)).json()["unread_messages"] == 4
    assert ctx.client.post(f"/api/v1/inbox/conversations/{MINE}/read", headers=h).json() == {"marked": 1}
    assert ctx.client.get("/api/v1/inbox/unread-count", headers=h).json()["unread_messages"] == 1
    row = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == MINE))
    assert row.is_read and row.read_by_user_id == ctx.staff.id and row.read_at is not None
    # Tin ngoài phạm vi không bị ảnh hưởng
    assert ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == THEIRS)).is_read is False
    listed = ctx.client.get("/api/v1/inbox/conversations", headers=h).json()["items"]
    assert next(i for i in listed if i["chat_id"] == MINE)["last_read_at"]


def test_messages_pagination_image_proxy_and_detail(ctx):
    seed(ctx)
    for n in range(10, 16):
        ingest(ctx, group_update(n, MINE, f"m{n}"))
    h = ctx.auth(ctx.staff)
    page = ctx.client.get(f"/api/v1/inbox/conversations/{MINE}/messages?limit=3", headers=h).json()
    assert page["has_more"] and [m["text"] for m in page["messages"]] == ["m13", "m14", "m15"]
    older = ctx.client.get(f"/api/v1/inbox/conversations/{MINE}/messages?limit=3&before_id={page['messages'][0]['id']}", headers=h).json()
    assert [m["text"] for m in older["messages"]] == ["m10", "m11", "m12"]
    photo = {"update_id": 8001, "message": {"message_id": 50, "date": int(NOW.timestamp()), "chat": {"id": int(MINE), "type": "supergroup", "title": "g"},
                                           "from": {"id": 5, "first_name": "K"}, "photo": [{"file_id": "s"}, {"file_id": "fid-1"}]}}
    ingest(ctx, photo)
    row = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.telegram_message_id == 50, TelegramMessage.chat_id == MINE))
    msgs = ctx.client.get(f"/api/v1/inbox/conversations/{MINE}/messages?limit=1", headers=h).json()["messages"]
    assert msgs[0]["has_image"] is True
    img = ctx.client.get(f"/api/v1/inbox/messages/{row.id}/image", headers=h)
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert img.headers["cache-control"] == "private, no-store" and "token" not in img.text.lower()
    detail = ctx.client.get(f"/api/v1/inbox/conversations/{MINE}", headers=h).json()
    assert [c["name"] for c in detail["customers"]] == ["Allowed"]
    assert ctx.client.get("/api/v1/inbox/conversations/-1999/messages", headers=ctx.auth(ctx.admin)).status_code == 404


def test_authorize_staff_route_whitelists_inbox_for_permitted_staff_only(ctx):
    def call(user, path, method="GET"):
        req = Request({"type": "http", "method": method, "path": path, "headers": [], "query_string": b"",
                       "client": ("203.0.113.9", 1), "server": ("x", 80), "scheme": "https"})
        cred = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_access_token(user.id, token_version=user.token_version))
        return authorize_staff_route(req, cred, ctx.db)
    assert call(ctx.staff, "/api/v1/inbox/stream") is None
    assert call(ctx.staff, "/api/v1/inbox/conversations/-1/messages", "POST") is None
    assert call(ctx.admin, "/api/v1/inbox/conversations") is None
    with pytest.raises(HTTPException) as exc:
        call(ctx.nosend, "/api/v1/inbox/conversations")
    assert exc.value.status_code == 403


# ------------------------------------------------------------------ SSE / pubsub

def run(coro):
    return asyncio.run(coro)


def test_webhook_message_reaches_only_authorized_subscribers(ctx):
    async def scenario():
        staff_sub = inbox_events.broker.subscribe(ctx.staff.id, svc.build_access(ctx.db, ctx.staff))
        admin_sub = inbox_events.broker.subscribe(ctx.admin.id, svc.build_access(ctx.db, ctx.admin))
        try:
            await asyncio.to_thread(ingest, ctx, group_update(21, THEIRS, "bí mật nhóm khác"))
            await asyncio.to_thread(ingest, ctx, group_update(22, MINE, "tin nhóm tôi"))
            await asyncio.sleep(0.05)
            staff_events = [staff_sub.queue.get_nowait() for _ in range(staff_sub.queue.qsize())]
            admin_events = [admin_sub.queue.get_nowait() for _ in range(admin_sub.queue.qsize())]
        finally:
            inbox_events.broker.unsubscribe(staff_sub)
            inbox_events.broker.unsubscribe(admin_sub)
        return staff_events, admin_events
    staff_events, admin_events = run(scenario())
    assert [(e["chat_id"], e["preview"]) for e in staff_events] == [(MINE, "tin nhóm tôi")]
    assert [e["chat_id"] for e in admin_events] == [THEIRS, MINE]
    assert staff_events[0]["direction"] == "INBOUND" and staff_events[0]["type"] == "message"
    assert not inbox_events.broker.has_subscribers()


def test_outbound_from_other_staff_is_pushed_and_never_to_out_of_scope(ctx):
    async def scenario():
        sub = inbox_events.broker.subscribe(ctx.staff.id, svc.build_access(ctx.db, ctx.staff))
        try:
            access = svc.build_access(ctx.db, ctx.admin)
            await asyncio.to_thread(svc.send_message, ctx.db, access, ctx.admin, ctx.connector, MINE, text="admin trả lời")
            await asyncio.to_thread(svc.send_message, ctx.db, access, ctx.admin, ctx.connector, THEIRS, text="kín")
            await asyncio.sleep(0.05)
            return [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
        finally:
            inbox_events.broker.unsubscribe(sub)
    events = run(scenario())
    assert len(events) == 1 and events[0]["direction"] == "OUTBOUND" and events[0]["sent_by_user_id"] == ctx.admin.id
    assert events[0]["chat_id"] == MINE and events[0]["sender_name"] == "Admin A"


def test_event_stream_ready_message_heartbeat_and_cleanup(ctx):
    async def scenario():
        sub = inbox_events.broker.subscribe(ctx.staff.id, svc.build_access(ctx.db, ctx.staff))
        gone = False

        async def disconnected():
            return gone
        gen = inbox_events.event_stream(sub, disconnected, heartbeat=0.02)
        first = await gen.__anext__()
        inbox_events.broker.publish({"type": "message", "chat_id": MINE, "preview": "p"})
        inbox_events.broker.publish({"type": "message", "chat_id": THEIRS, "preview": "no"})
        second = await gen.__anext__()
        beat = await gen.__anext__()
        gone = True
        rest = [chunk async for chunk in gen]
        return first, second, beat, rest
    first, second, beat, rest = run(scenario())
    assert first.startswith("event: ready")
    assert second.startswith("event: message") and '"chat_id": "%s"' % MINE in second and THEIRS not in second
    assert beat == ": keepalive\n\n"
    assert not inbox_events.broker.has_subscribers()


def test_event_stream_overflow_resync_and_revoked_access(ctx):
    async def scenario():
        sub = inbox_events.broker.subscribe(ctx.staff.id, inbox_events.ChatAccess(True))
        for n in range(inbox_events.QUEUE_SIZE + 5):
            inbox_events.broker.publish({"type": "message", "chat_id": MINE, "preview": str(n)})
        await asyncio.sleep(0.05)
        assert sub.overflowed

        async def alive():
            return False
        gen = inbox_events.event_stream(sub, alive, refresh_access=lambda: None, heartbeat=0.01, refresh_every=0.0)
        chunks = [c async for c in gen]  # refresh_access=None → đóng luồng sau vòng đầu
        return chunks
    chunks = run(scenario())
    assert chunks[0].startswith("event: ready") and any(c.startswith("event: resync") for c in chunks)
    assert not inbox_events.broker.has_subscribers()


def test_stream_endpoint_scope_and_headers(ctx):
    async def open_stream(user):
        request = SimpleNamespace(is_disconnected=lambda: asyncio.sleep(0, result=True))
        return await inbox_api.stream(request, user, ctx.db)
    # Không có can_send_telegram → dependency inbox_user từ chối (403); đã kiểm ở test 403.
    with pytest.raises(HTTPException) as exc:
        inbox_api.inbox_user(ctx.nosend)
    assert exc.value.status_code == 403
    assert ctx.client.get("/api/v1/inbox/stream").status_code == 401
    resp = run(open_stream(ctx.staff))
    assert resp.media_type == "text/event-stream"
    assert resp.headers["cache-control"] == "no-cache, no-transform" and resp.headers["x-accel-buffering"] == "no"

    async def drain():
        return [c async for c in resp.body_iterator]
    assert run(drain())[0].startswith("event: ready")
    assert not inbox_events.broker.has_subscribers()
