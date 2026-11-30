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
