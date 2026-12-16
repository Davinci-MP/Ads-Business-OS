"""D-105: Danh bạ /inbox, nhắn mở đầu cho khách chưa từng nhắn, lỗi Telegram 'bot can't initiate conversation'."""
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1 import inbox as inbox_api
from app.api.v1.inbox import router as inbox_router
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, _api_description
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.models.customer import Customer
from app.models.staff import StaffUser
from app.models.team import Team
from app.models.telegram import TelegramMessage

G_MINE, G_OTHER, G_TEAM = "-100840001", "-100840002", "-100840003"


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "contacts-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "local")
    admin = StaffUser(username="c-admin", role="ADMIN", password_hash="x", is_active=True)
    staff = StaffUser(username="c-staff", role="STAFF_OPS", password_hash="x", is_active=True, permissions=["can_send_telegram"])
    db.add_all([admin, staff])
    db.flush()
    mine = Customer(name="Khach Cua Toi", telegram_chat_id="8801", telegram_username="khach_toi", group_chat_id=G_MINE,
                    extra_telegram_contacts_json=json.dumps([{"chat_id": "8802", "username": "phu_toi"}]))
    other = Customer(name="Khach Khac", telegram_chat_id="9901", telegram_username="khach_khac", group_chat_id=G_OTHER)
    nolink = Customer(name="Chua Lien Ket")
    db.add_all([mine, other, nolink])
    db.flush()
    staff.assigned_customer_ids = [mine.id]
    db.add(TelegramMessage(chat_id="9901", customer_id=other.id, direction="INBOUND", text="đã nhắn trước"))
    db.commit()
    connector = TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900"])
    app = FastAPI()
    app.include_router(inbox_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(inbox_api, "get_configured_telegram_connector", lambda _db: connector)
    return SimpleNamespace(db=db, admin=admin, staff=staff, mine=mine, other=other, connector=connector, client=TestClient(app),
                           auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def test_contacts_include_linked_customers_without_messages_and_scope_staff(ctx):
    admin = ctx.client.get("/api/v1/inbox/contacts", headers=ctx.auth(ctx.admin)).json()
    by_chat = {i["chat_id"]: i for i in admin["items"]}
    assert set(by_chat) == {"8801", "8802", G_MINE, "9901", G_OTHER}  # khách chưa liên kết Telegram không có
    assert by_chat["8801"] == {"chat_id": "8801", "customer_id": ctx.mine.id, "customer_name": "Khach Cua Toi",
                               "telegram_username": "khach_toi", "chat_type": "private", "group_title": None,
                               "customer_count": 1, "has_messages": False}
    assert by_chat["8802"]["telegram_username"] == "phu_toi" and by_chat["8802"]["has_messages"] is False
    assert by_chat["9901"]["has_messages"] is True
    group = by_chat[G_MINE]
    assert group["chat_type"] == "group" and group["customer_name"] == "Khach Cua Toi" and group["group_title"]
    staff = ctx.client.get("/api/v1/inbox/contacts", headers=ctx.auth(ctx.staff)).json()
    assert {i["chat_id"] for i in staff["items"]} == {"8801", "8802", G_MINE}
    found = ctx.client.get("/api/v1/inbox/contacts?q=@phu_toi", headers=ctx.auth(ctx.admin)).json()
    assert [i["chat_id"] for i in found["items"]] == ["8802"]
    assert ctx.client.get(f"/api/v1/inbox/contacts?q=%23{ctx.other.id}", headers=ctx.auth(ctx.admin)).json()["total"] == 2
    assert ctx.client.get("/api/v1/inbox/contacts").status_code == 401


def test_open_and_send_first_message_to_customer_without_history(ctx):
    h = ctx.auth(ctx.staff)
    assert ctx.client.get("/api/v1/inbox/conversations/8801/messages", headers=h).json()["messages"] == []
    detail = ctx.client.get("/api/v1/inbox/conversations/8801", headers=h).json()
    assert [c["name"] for c in detail["customers"]] == ["Khach Cua Toi"]
    listed = ctx.client.get("/api/v1/inbox/conversations", headers=h).json()["items"]
    assert listed == []  # chưa có tin nào: chưa xuất hiện trong hội thoại chính
    r = ctx.client.post("/api/v1/inbox/conversations/8801/messages", headers=h, json={"text": "Chào anh, em bên VEX ạ"})
    assert r.status_code == 200, r.text
    row = ctx.db.get(TelegramMessage, r.json()["id"])
    assert (row.direction, row.chat_id, row.sent_by_user_id, row.status, row.customer_id) == ("OUTBOUND", "8801", ctx.staff.id, "SENT", ctx.mine.id)
    assert ctx.connector.sent_messages[-1]["chat_id"] == "8801"
    listed = ctx.client.get("/api/v1/inbox/conversations", headers=h).json()["items"]
    assert [(i["chat_id"], i["status"], i["customer_name"]) for i in listed] == [("8801", "REPLIED", "Khach Cua Toi")]
    contact = next(i for i in ctx.client.get("/api/v1/inbox/contacts", headers=h).json()["items"] if i["chat_id"] == "8801")
    assert contact["has_messages"] is True
    # Nhóm gắn khách cũng nhắn mở đầu được
    assert ctx.client.post(f"/api/v1/inbox/conversations/{G_MINE}/messages", headers=h, json={"text": "Chào cả nhóm"}).status_code == 200


def test_out_of_scope_and_unknown_chat_are_blocked(ctx):
    h = ctx.auth(ctx.staff)
    for chat in ("9901", G_OTHER, "123456789", "-100999999"):  # ngoài phạm vi, và chat lạ không thuộc khách nào
        assert ctx.client.get(f"/api/v1/inbox/conversations/{chat}/messages", headers=h).status_code == 403
        assert ctx.client.get(f"/api/v1/inbox/conversations/{chat}", headers=h).status_code == 403
        assert ctx.client.post(f"/api/v1/inbox/conversations/{chat}/messages", headers=h, json={"text": "x"}).status_code == 403
    assert ctx.connector.sent_messages == []
    # Admin gửi chat lạ -> 404, không gửi gì; gửi khách chưa có lịch sử -> OK
    ha = ctx.auth(ctx.admin)
    assert ctx.client.post("/api/v1/inbox/conversations/123456789/messages", headers=ha, json={"text": "x"}).status_code == 404
    assert ctx.client.post("/api/v1/inbox/conversations/8802/messages", headers=ha, json={"text": "hi"}).status_code == 200


@pytest.mark.parametrize("description,expected", [
    ("Forbidden: bot can't initiate conversation with a user", "/start"),
    ("Forbidden: bot was blocked by the user", "chặn bot"),
    ("Bad Request: chat not found", "không tìm thấy"),
])
def test_telegram_forbidden_errors_get_vietnamese_message(ctx, monkeypatch, description, expected):
    def boom(*a, **k):
        raise TelegramAPIError("Telegram API trả lỗi (HTTP 403) khi gửi tới chat 8801", description=description)
    monkeypatch.setattr(ctx.connector, "send_message", boom)
    r = ctx.client.post("/api/v1/inbox/conversations/8801/messages", headers=ctx.auth(ctx.staff), json={"text": "hi"})
    assert r.status_code == 409 and expected.lower() in r.json()["detail"].lower()
    row = ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == "8801"))
    assert row.status == "FAILED" and expected.lower() in row.send_error.lower() and row.sent_by_user_id == ctx.staff.id


def test_unmapped_telegram_error_stays_502_and_description_parser(ctx, monkeypatch):
    monkeypatch.setattr(ctx.connector, "send_message", lambda *a, **k: (_ for _ in ()).throw(TelegramAPIError("lỗi mạng")))
    r = ctx.client.post("/api/v1/inbox/conversations/8801/messages", headers=ctx.auth(ctx.staff), json={"text": "hi"})
    assert r.status_code == 502 and r.json()["detail"] == "lỗi mạng"

    class Resp:
        def __init__(self, body): self.body = body
        def json(self):
            if isinstance(self.body, Exception): raise self.body
            return self.body
    assert _api_description(Resp({"ok": False, "description": "Forbidden: bot can't initiate conversation with a user"})).startswith("Forbidden")
    assert _api_description(Resp(ValueError())) is None and _api_description(Resp({"ok": False})) is None
