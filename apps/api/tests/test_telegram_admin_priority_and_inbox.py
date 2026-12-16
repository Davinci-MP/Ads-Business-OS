"""Kiểm thử ưu tiên số 1 cho admin_chat_id và hộp thư tin nhắn Telegram khách hàng trên Dashboard."""

from decimal import Decimal

from sqlalchemy import select

from app.api.v1.telegram_bot import TelegramMessageReplyRequest, reply_customer_telegram_message
from app.connectors.telegram import TelegramBotConnector
from app.models.customer import Customer
from app.models.staff import StaffCustomerAssignment, StaffMember
from app.models.telegram import TelegramBotConfig, TelegramMessage
from app.services.dashboard import operational_dashboard
from app.services.staff_crm import STATUS_ACTIVE, parse_staff_customer_scope, sync_staff_telegram_scope
from app.services.telegram_bot import TelegramBotAgent


def test_admin_chat_id_priority_over_customer_and_staff_scope(db):
    admin_cid = "1917365443"
    cust_other = Customer(name="OTHER_CUST", is_active=True)
    # Kịch bản thực tế bị lỗi: admin_chat_id vô tình nằm trong Customer và StaffMember
    cust_same = Customer(
        name="ADMIN_TEST_CUST",
        telegram_chat_id=admin_cid,
        telegram_username="boss_admin",
        is_active=True,
    )
    db.add_all([cust_other, cust_same])
    db.flush()

    member = StaffMember(
        name="Boss Staff",
        telegram_chat_id=admin_cid,
        status=STATUS_ACTIVE,
    )
    db.add(member)
    db.flush()

    db.add(
        StaffCustomerAssignment(
            staff_id=member.id,
            customer_id=cust_other.id,
            commission_rate=Decimal("0.10"),
            is_active=True,
        )
    )
    cfg = TelegramBotConfig(
        admin_chat_id=admin_cid,
        allowed_chat_ids=admin_cid,
        is_active=True,
    )
    db.add(cfg)
    db.flush()

    # sync_staff_telegram_scope không được phép đưa admin_chat_id vào scope giới hạn
    sync_staff_telegram_scope(db)
    db.refresh(cfg)
    scope = parse_staff_customer_scope(cfg.staff_customer_scope)
    assert admin_cid not in scope

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id=admin_cid, allowed_chat_ids=[admin_cid])
    bot = TelegramBotAgent(telegram_connector=notifier)

    is_staff, is_admin, allowed_cids = bot._staff_actor_context(
        db,
        {"id": int(admin_cid), "type": "private"},
        {"id": int(admin_cid), "username": "boss_admin"},
    )
    assert is_staff is True
    assert is_admin is True
    assert allowed_cids is None

    # Admin gọi /menu phải nhận menu nhân viên/admin chứ không bị hạ xuống khách hàng
    res = bot.process_update(
        db,
        {
            "update_id": 91001,
            "message": {
                "chat": {"id": int(admin_cid), "type": "private"},
                "from": {"id": int(admin_cid), "username": "boss_admin"},
                "text": "/menu",
            },
        },
    )
    assert res["status"] == "processed"
    assert "MENU" in res["text"]


def test_customer_plain_text_saved_forwarded_and_replied_via_dashboard(db, monkeypatch):
    cust = Customer(
        name="XINZHAO_VIP",
        telegram_chat_id="666001",
        telegram_username="xinzhao_vip",
        allow_bot_inbox=True,
        is_active=True,
    )
    db.add(cust)
    db.flush()

    staff = StaffMember(
        name="NV Minh",
        telegram_chat_id="777002",
        status=STATUS_ACTIVE,
    )
    db.add(staff)
    db.flush()

    db.add(
        StaffCustomerAssignment(
            staff_id=staff.id,
            customer_id=cust.id,
            commission_rate=Decimal("0.10"),
            is_active=True,
        )
    )
    db.add(TelegramBotConfig(admin_chat_id="admin_999", allowed_chat_ids="admin_999,777002", is_active=True))
    db.flush()

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="admin_999", allowed_chat_ids=["admin_999", "777002"])
    bot = TelegramBotAgent(telegram_connector=notifier)

    # Khách nhắn tin text thường tới Bot
    bot.process_update(
        db,
        {
            "update_id": 92001,
            "message": {
                "chat": {"id": 666001, "type": "private"},
                "from": {"id": 666001, "username": "xinzhao_vip", "first_name": "Xinzhao"},
                "text": "Ad ơi kiểm tra giúp mình camp mới nhé",
            },
        },
    )

    # 1. Đã lưu DB INBOUND
    saved = db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == "666001"))
    assert saved is not None
    assert saved.direction == "INBOUND"
    assert saved.is_read is False
    assert saved.customer_id == cust.id
    assert "kiểm tra giúp mình" in saved.text

    # 2. Đã forward tới Admin và Nhân viên phụ trách
    assert any(m["chat_id"] == "admin_999" and "XINZHAO_VIP" in m["text"] for m in notifier.sent_messages)
    assert any(m["chat_id"] == "777002" and "XINZHAO_VIP" in m["text"] for m in notifier.sent_messages)

    # 3. Trả về trong operational_dashboard
    dash = operational_dashboard(db)
    inbox = dash["recent_telegram_messages"]
    assert inbox["unread_count"] >= 1
    assert any(item["chat_id"] == "666001" and item["customer_name"] == "XINZHAO_VIP" for item in inbox["items"])

    # 4. Admin trả lời nhanh từ web -> gửi Telegram, lưu OUTBOUND, đánh dấu đã đọc
    monkeypatch.setattr("app.api.v1.telegram_bot.get_configured_telegram_connector", lambda _db: notifier)
    reply_res = reply_customer_telegram_message(
        TelegramMessageReplyRequest(chat_id="666001", customer_id=cust.id, text="Dạ bên mình đang check ngay ạ"),
        db=db,
    )
    assert reply_res["ok"] is True
    db.refresh(saved)
    assert saved.is_read is True
    assert any(m["chat_id"] == "666001" and "đang check ngay" in m["text"] for m in notifier.sent_messages)


def test_3_tier_bot_inbox_classification_and_mark_read_sync(db):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app

    db.query(TelegramMessage).delete()
    db.flush()

    tg_cfg = TelegramBotConfig(admin_chat_id="1000", allowed_chat_ids="1000", is_active=True)
    db.add(tg_cfg)

    cust_denied = Customer(
        name="TIER2_DENIED",
        telegram_chat_id="667002",
        telegram_username="tier2_denied",
        allow_bot_inbox=False,
        is_active=True,
    )
    cust_allowed = Customer(
        name="TIER3_ALLOWED",
        telegram_chat_id="667003",
        telegram_username="tier3_allowed",
        allow_bot_inbox=True,
        is_active=True,
    )
    db.add_all([cust_denied, cust_allowed])
    db.commit()

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="1000", allowed_chat_ids=["1000"])
    bot = TelegramBotAgent(telegram_connector=notifier)

    try:
        # Tầng 1: Khách mới chưa gắn ID -> trả Chat ID + Username, KHÔNG lưu DB
        r1 = bot.process_update(
            db,
            {
                "update_id": 991001,
                "message": {
                    "chat": {"id": 667001, "type": "private"},
                    "from": {"id": 667001, "username": "guest_new"},
                    "text": "Alo admin ơi mình muốn thuê TK",
                },
            },
        )
        assert r1["tier"] == "unlinked_info"
        assert "667001" in r1["text"]
        assert "@guest_new" in r1["text"]
        # D-103: tin vẫn được lưu để Admin trả lời qua /inbox (chỉ Admin thấy vì chưa gắn khách)
        assert db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == "667001")).direction == "INBOUND"

        # Tầng 2: Khách đã gắn ID nhưng allow_bot_inbox=False -> từ chối, KHÔNG lưu DB
        r2 = bot.process_update(
            db,
            {
                "update_id": 991002,
                "message": {
                    "chat": {"id": 667002, "type": "private"},
                    "from": {"id": 667002, "username": "tier2_denied"},
                    "text": "Gửi yêu cầu giao việc",
                },
            },
        )
        assert r2["status"] == "rejected"
        assert r2["reason"] == "bot_inbox_not_allowed"
        assert db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == "667002")).direction == "INBOUND"  # lưu, không chuyển tiếp

        # Tầng 3: Khách được chỉ định (allow_bot_inbox=True) nhắn 2 tin -> gom 1 dòng, forward Admin nút msg_read:
        bot.process_update(
            db,
            {
                "update_id": 991003,
                "message": {
                    "chat": {"id": 667003, "type": "private"},
                    "from": {"id": 667003, "username": "tier3_allowed"},
                    "text": "Tin 1: nạp thêm giúp mình",
                },
            },
        )
        bot.process_update(
            db,
            {
                "update_id": 991004,
                "message": {
                    "chat": {"id": 667003, "type": "private"},
                    "from": {"id": 667003, "username": "tier3_allowed"},
                    "text": "Tin 2: mở thêm 2 TKQC nữa",
                },
            },
        )

        admin_fwd = [m for m in notifier.sent_messages if str(m["chat_id"]) == "1000" and "TIER3_ALLOWED" in m["text"]]
        assert len(admin_fwd) >= 1
        assert admin_fwd[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"msg_read:{cust_allowed.id}"

        dash = operational_dashboard(db)
        inbox = dash["recent_telegram_messages"]
        assert inbox["unread_count"] == 2
        tier3_items = [i for i in inbox["items"] if i["customer_id"] == cust_allowed.id]
        assert len(tier3_items) == 1
        assert tier3_items[0]["unread_count"] == 2
        assert "Tin 2" in tier3_items[0]["text"]

        # Bấm nút ✅ Đã xử lý / Đã xong trên Telegram -> unread_count về 0
        cb_res = bot.process_update(
            db,
            {
                "update_id": 991005,
                "callback_query": {
                    "id": "cb_read_1",
                    "from": {"id": 1000, "username": "admin"},
                    "message": {"chat": {"id": 1000, "type": "private"}},
                    "data": f"msg_read:{cust_allowed.id}",
                },
            },
        )
        assert cb_res["status"] == "processed"
        assert operational_dashboard(db)["recent_telegram_messages"]["unread_count"] == 0

        # Kiểm tra endpoint POST /api/v1/telegram/messages/mark-read
        bot.process_update(
            db,
            {
                "update_id": 991006,
                "message": {
                    "chat": {"id": 667003, "type": "private"},
                    "from": {"id": 667003, "username": "tier3_allowed"},
                    "text": "Tin 3: test mark-read API",
                },
            },
        )
        assert operational_dashboard(db)["recent_telegram_messages"]["unread_count"] == 1
        app.dependency_overrides[get_db] = lambda: db
        try:
            client = TestClient(app)
            mr = client.post("/api/v1/telegram/messages/mark-read", json={"mark_all": True})
            assert mr.status_code == 200
            assert mr.json()["marked_count"] == 3  # gồm 2 tin chat riêng chưa liên kết/chưa cấp quyền nay cũng được lưu (D-103)
            assert operational_dashboard(db)["recent_telegram_messages"]["unread_count"] == 0

            # Kiểm tra endpoint bulk PUT /api/v1/customers/bot-inbox/bulk
            bulk1 = client.put(
                "/api/v1/customers/bot-inbox/bulk",
                json={"enabled_customer_ids": [cust_denied.id, cust_allowed.id]},
            )
            assert bulk1.status_code == 200
            assert bulk1.json()["enabled_count"] >= 2
            db.refresh(cust_denied)
            db.refresh(cust_allowed)
            assert cust_denied.allow_bot_inbox is True
            assert cust_allowed.allow_bot_inbox is True

            bulk2 = client.put(
                "/api/v1/customers/bot-inbox/bulk",
                json={"enabled_customer_ids": [cust_allowed.id]},
            )
            assert bulk2.status_code == 200
            db.refresh(cust_denied)
            db.refresh(cust_allowed)
            assert cust_denied.allow_bot_inbox is False
            assert cust_allowed.allow_bot_inbox is True
            client.close()
        finally:
            app.dependency_overrides.clear()
    finally:
        db.query(TelegramMessage).filter(TelegramMessage.chat_id.in_(["667001", "667002", "667003"])).delete()
        db.query(Customer).filter(Customer.id.in_([cust_denied.id, cust_allowed.id])).delete()
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()
