"""D-106: Web Push VAPID cho /inbox: cấu hình, subscription, thu hồi, RBAC phạm vi, 410 Gone, không chặn webhook."""
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db as db_module
from app.api.v1.inbox import router as inbox_router
from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.models.customer import Customer
from app.models.push import PushSubscription
from app.models.staff import StaffUser
from app.models.telegram import TelegramMessage
from app.services import push_notify
from app.services.telegram_bot import TelegramBotAgent

NOW = int(datetime(2026, 12, 16, 3, 0, tzinfo=timezone.utc).timestamp())
G_A, G_B, G_FREE = "-100850001", "-100850002", "-100850003"
EP = "https://push.example.test/send/"


class FakePush:
    def __init__(self):
        self.calls, self.fail = [], {}

    def __call__(self, subscription_info, data, vapid_private_key, vapid_claims, ttl=None, timeout=None):
        endpoint = subscription_info["endpoint"]
        self.calls.append({"endpoint": endpoint, "data": data, "claims": vapid_claims})
        if endpoint in self.fail:
            exc = Exception("push service error")
            exc.response = SimpleNamespace(status_code=self.fail[endpoint])
            raise exc
        return SimpleNamespace(status_code=201)

    def endpoints(self):
        return [c["endpoint"] for c in self.calls]


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    keys = push_notify.generate_keys()
    monkeypatch.setattr(settings, "vapid_public_key", keys["public"])
    monkeypatch.setattr(settings, "vapid_private_key", keys["private"])
    monkeypatch.setattr(settings, "staff_auth_secret", "push-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "local")
    fake = FakePush()
    monkeypatch.setattr(push_notify, "webpush", fake)
    monkeypatch.setattr(push_notify, "_submit", lambda fn, *a: fn(*a))
    monkeypatch.setattr(db_module, "SessionLocal", lambda: nullcontext(db))
    perms = ["can_send_telegram"]
    admin = StaffUser(username="p-admin", role="ADMIN", password_hash="x", is_active=True)
    staff_a = StaffUser(username="p-a", role="STAFF_OPS", password_hash="x", is_active=True, permissions=perms)
    staff_b = StaffUser(username="p-b", role="STAFF_OPS", password_hash="x", is_active=True, permissions=perms)
    db.add_all([admin, staff_a, staff_b])
    db.flush()
    cust_a = Customer(name="Khach A", telegram_chat_id="8801", telegram_username="ka", group_chat_id=G_A)
    cust_b = Customer(name="Khach B", telegram_chat_id="8802", telegram_username="kb", group_chat_id=G_B)
    db.add_all([cust_a, cust_b])
    db.flush()
    staff_a.assigned_customer_ids = [cust_a.id]
    staff_b.assigned_customer_ids = [cust_b.id]
    db.commit()
    tg = TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900"])
    monkeypatch.setattr("app.api.v1.inbox.get_configured_telegram_connector", lambda _db: tg)
    app = FastAPI()
    app.include_router(inbox_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    return SimpleNamespace(db=db, fake=fake, admin=admin, a=staff_a, b=staff_b, cust_a=cust_a, tg=tg,
                           client=TestClient(app), agent=TelegramBotAgent(telegram_connector=tg),
                           auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def sub(ctx, user, n, **kw):
    r = ctx.client.post("/api/v1/inbox/push/subscribe", headers=ctx.auth(user),
                        json={"endpoint": f"{EP}{n}", "keys": {"p256dh": "pk" + str(n), "auth": "au" + str(n)}})
    assert r.status_code == 200, r.text
    return f"{EP}{n}"


def group_msg(mid, gid, text="xin chào", photo=False):
    msg = {"message_id": mid, "date": NOW, "chat": {"id": int(gid), "type": "supergroup", "title": f"Nhóm {gid}"},
           "from": {"id": 5555, "first_name": "Khách", "username": "kh"}}
    msg["caption" if photo else "text"] = text
    if photo:
        msg["photo"] = [{"file_id": "s"}, {"file_id": f"f{mid}"}]
    return {"update_id": 60000 + mid, "message": msg}


def private_msg(mid, chat, text):
    return {"update_id": 61000 + mid, "message": {"message_id": mid, "date": NOW, "text": text,
            "chat": {"id": int(chat), "type": "private"}, "from": {"id": int(chat), "username": "u", "first_name": "K"}}}


def test_vapid_public_key_enabled_and_disabled(ctx, monkeypatch):
    r = ctx.client.get("/api/v1/inbox/push/vapid-public-key", headers=ctx.auth(ctx.admin)).json()
    assert r["enabled"] is True and r["public_key"] == settings.vapid_public_key and "private" not in str(r).lower()
    assert ctx.client.get("/api/v1/inbox/push/vapid-public-key").status_code == 401
    monkeypatch.setattr(settings, "vapid_private_key", "")
    assert ctx.client.get("/api/v1/inbox/push/vapid-public-key", headers=ctx.auth(ctx.admin)).json() == {"enabled": False, "public_key": None}
    r = ctx.client.post("/api/v1/inbox/push/subscribe", headers=ctx.auth(ctx.admin), json={"endpoint": EP + "x", "keys": {"p256dh": "a", "auth": "b"}})
    assert r.status_code == 503
    assert ctx.client.post("/api/v1/inbox/push/test", headers=ctx.auth(ctx.admin)).json()["enabled"] is False
    assert push_notify.generate_keys()["public"] and ctx.fake.calls == []


def test_subscribe_unsubscribe_and_user_switch_on_same_endpoint(ctx):
    ep = sub(ctx, ctx.a, 1)
    row = ctx.db.scalar(select(PushSubscription))
    assert (row.user_id, row.is_active, row.token_version) == (ctx.a.id, True, ctx.a.token_version)
    assert ctx.client.post("/api/v1/inbox/push/subscribe", headers=ctx.auth(ctx.a), json={"endpoint": "http://x.test/a", "keys": {"p256dh": "a", "auth": "b"}}).status_code == 422
    # Cùng trình duyệt, user B đăng nhập: gán lại cho B
    sub(ctx, ctx.b, 1)
    ctx.db.refresh(row)
    assert row.user_id == ctx.b.id and len(ctx.db.scalars(select(PushSubscription)).all()) == 1
    # A không thể hủy subscription của B
    assert ctx.client.post("/api/v1/inbox/push/unsubscribe", headers=ctx.auth(ctx.a), json={"endpoint": ep}).json() == {"removed": 0}
    assert ctx.client.post("/api/v1/inbox/push/unsubscribe", headers=ctx.auth(ctx.b), json={"endpoint": ep}).json() == {"removed": 1}
    assert ctx.db.scalars(select(PushSubscription)).all() == []


def test_test_endpoint_sends_only_to_own_devices(ctx):
    sub(ctx, ctx.a, 1); sub(ctx, ctx.a, 2); sub(ctx, ctx.b, 3)
    r = ctx.client.post("/api/v1/inbox/push/test", headers=ctx.auth(ctx.a)).json()
    assert r == {"enabled": True, "sent": 2, "failed": 0, "devices": 2}
    assert sorted(ctx.fake.endpoints()) == [EP + "1", EP + "2"]
    assert ctx.fake.calls[0]["claims"]["sub"] == settings.vapid_subject


def test_subscriptions_revoked_when_user_locked_or_password_changed(ctx):
    sub(ctx, ctx.a, 1); sub(ctx, ctx.b, 2); sub(ctx, ctx.admin, 3)
    ctx.a.token_version += 1  # đổi mật khẩu / reset phiên
    ctx.b.is_active = False   # khóa tài khoản
    ctx.db.commit()
    states = {s.endpoint: s.is_active for s in ctx.db.scalars(select(PushSubscription))}
    assert states == {EP + "1": False, EP + "2": False, EP + "3": True}
    # Nhận tin mới: thu hồi rồi thì không ai ngoài Admin nhận
    ctx.agent.process_update(ctx.db, group_msg(1, G_A))
    assert ctx.fake.endpoints() == [EP + "3"]


def test_backstop_skips_subscription_with_stale_token_version(ctx):
    sub(ctx, ctx.a, 1)
    ctx.db.execute(StaffUser.__table__.update().where(StaffUser.id == ctx.a.id).values(token_version=99))  # không qua ORM
    ctx.db.commit(); ctx.db.expire_all()
    ctx.agent.process_update(ctx.db, group_msg(2, G_A))
    assert ctx.fake.calls == [] and ctx.db.scalar(select(PushSubscription)).is_active is False


def test_inbound_push_respects_staff_scope(ctx):
    sub(ctx, ctx.admin, 1); sub(ctx, ctx.a, 2); sub(ctx, ctx.b, 3)
    ctx.agent.process_update(ctx.db, group_msg(10, G_A, "Khách A cần hỗ trợ gấp"))
    assert sorted(ctx.fake.endpoints()) == [EP + "1", EP + "2"]  # Admin + Staff A, KHÔNG có Staff B
    import json
    payload = json.loads(ctx.fake.calls[0]["data"])
    assert set(payload) == {"title", "body", "chat_id", "url", "tag"}
    assert payload["body"] == "Khách A cần hỗ trợ gấp" and payload["url"] == f"/inbox?chat_id={G_A}" and payload["tag"] == f"inbox-{G_A}"
    ctx.fake.calls.clear()
    ctx.agent.process_update(ctx.db, group_msg(11, G_B))               # nhóm của B
    assert sorted(ctx.fake.endpoints()) == [EP + "1", EP + "3"]
    ctx.fake.calls.clear()
    ctx.agent.process_update(ctx.db, group_msg(12, G_FREE))            # nhóm chưa gắn khách: chỉ Admin
    assert ctx.fake.endpoints() == [EP + "1"]
    ctx.fake.calls.clear()
    ctx.agent.process_update(ctx.db, private_msg(13, "8801", "chat riêng khách A"))  # chat riêng (khách chưa bật bot inbox vẫn lưu)
    assert sorted(ctx.fake.endpoints()) == [EP + "1", EP + "2"]
    assert len(ctx.db.scalars(select(TelegramMessage)).all()) == 4


def test_image_payload_and_internal_messages_do_not_push(ctx):
    sub(ctx, ctx.admin, 1)
    ctx.agent.process_update(ctx.db, group_msg(20, G_A, "", photo=True))
    import json
    assert json.loads(ctx.fake.calls[0]["data"])["body"] == "[Hình ảnh]"
    ctx.fake.calls.clear()
    row = ctx.db.scalar(select(TelegramMessage).order_by(TelegramMessage.id.desc()))
    row.sender_role = "STAFF"
    push_notify.notify_inbound(row)                       # nhân sự trong nhóm: không bắn
    row.sender_role, row.direction = "CUSTOMER", "OUTBOUND"
    push_notify.notify_inbound(row)                       # tin gửi đi: không bắn
    assert ctx.fake.calls == []
    # Staff gửi từ /inbox cũng không tạo push
    ctx.client.post(f"/api/v1/inbox/conversations/{G_A}/messages", headers=ctx.auth(ctx.admin), json={"text": "trả lời"})
    assert ctx.fake.calls == []


def test_gone_subscription_is_deactivated_and_other_errors_recorded(ctx):
    sub(ctx, ctx.admin, 1); sub(ctx, ctx.admin, 2); sub(ctx, ctx.admin, 3)
    ctx.fake.fail = {EP + "1": 410, EP + "2": 404, EP + "3": 500}
    ctx.agent.process_update(ctx.db, group_msg(30, G_A))
    rows = {s.endpoint: s for s in ctx.db.scalars(select(PushSubscription))}
    assert [rows[EP + str(n)].is_active for n in (1, 2, 3)] == [False, False, True]
    assert "HTTP 500" in rows[EP + "3"].last_error and rows[EP + "3"].last_success_at is None
    # lần sau chỉ còn thiết bị còn sống
    ctx.fake.calls.clear()
    ctx.agent.process_update(ctx.db, group_msg(31, G_A))
    assert ctx.fake.endpoints() == [EP + "3"]


def test_push_does_not_block_webhook_processing(ctx, monkeypatch):
    sub(ctx, ctx.admin, 1)
    monkeypatch.setattr(push_notify, "_submit", push_notify._executor.submit)  # thread thật
    done = threading.Event()

    def slow(subscription_info, data, vapid_private_key, vapid_claims, ttl=None, timeout=None):
        time.sleep(0.4)
        done.set()
        return SimpleNamespace(status_code=201)
    monkeypatch.setattr(push_notify, "webpush", slow)
    started = time.perf_counter()
    ctx.agent.process_update(ctx.db, group_msg(40, G_A))
    assert time.perf_counter() - started < 0.3 and not done.is_set()
    assert done.wait(3)
    time.sleep(0.3)  # để thread nền commit xong trước khi fixture đóng phiên


def test_everything_still_works_without_vapid(ctx, monkeypatch):
    monkeypatch.setattr(settings, "vapid_public_key", "")
    res = ctx.agent.process_update(ctx.db, group_msg(50, G_A))
    assert ctx.fake.calls == [] and ctx.db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == G_A)) is not None
