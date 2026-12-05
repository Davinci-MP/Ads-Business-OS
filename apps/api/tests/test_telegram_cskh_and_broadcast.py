"""Kiểm thử Bot CSKH 4 lệnh + nút bấm 1 chạm và task gửi tin nhắn tự động hàng ngày."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.connectors.telegram import TelegramBotConnector
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.app_settings import save_daily_broadcast_config
from app.services.daily_customer_broadcast import run_daily_customer_broadcast_job
from app.services.telegram_bot import TelegramBotAgent


def test_cskh_4_commands_callbacks_and_isolation(db):
    c1 = Customer(
        name="KHACH_MOT",
        telegram_chat_id="880001",
        telegram_username="khach_mot",
        is_active=True,
    )
    c2 = Customer(
        name="KHACH_HAI",
        telegram_chat_id="880002",
        telegram_username="khach_hai",
        is_active=True,
    )
    db.add_all([c1, c2])
    db.flush()

    via = ViaProfile(
        uid="1000999888",
        profile_name="VIA_CSKH_TEST",
        profile_dir="via_cskh_dir",
        user_agent="Mozilla/5.0",
        encrypted_credentials="fixture_enc",
    )
    db.add(via)
    db.flush()

    # TKQC: c1 có 1 LIVE + 1 DIE; c2 có 1 LIVE khác
    db.add_all([
        SyncedAdAccount(via_profile_id=via.id, act_id="act_10000001", name="TK_C1_LIVE", account_status=1, customer_id=c1.id),
        SyncedAdAccount(via_profile_id=via.id, act_id="act_10000002", name="TK_C1_DIE", account_status=2, customer_id=c1.id),
        SyncedAdAccount(via_profile_id=via.id, act_id="act_20000001", name="TK_C2_LIVE", account_status=1, customer_id=c2.id),
    ])

    now_utc = datetime(2027, 1, 10, 3, 0, tzinfo=timezone.utc)
    src = SheetReportSource(
        period="2027-01",
        spreadsheet_id="sheet_cskh_1",
        name="Tháng 01/2027",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.flush()
    db.add(
        SheetReportCustomerLink(
            source_id=src.id,
            sheet_id=501,
            source_title="KHACH_MOT",
            customer_id=c1.id,
            active=True,
        )
    )
    db.add(
        SheetReportSnapshot(
            source_id=src.id,
            read_at=now_utc,
            mapping_version="v1",
            mapping_config={},
            quality="GOOD",
            report={
                "customers": [
                    {
                        "sheet_id": 501,
                        "tab_source_totals": {
                            "spend_vnd": {"value": "5000000"},
                            "current_balance": {"value": "2500000"},
                        },
                        "daily": [{"business_date": "2027-01-09", "spend_by_currency": {"VND": "500000"}}],
                    }
                ]
            },
        )
    )
    db.flush()

    tg = TelegramBotConnector(bot_token=None, admin_chat_id="999999")
    bot = TelegramBotAgent(telegram_connector=tg)

    # 1. Khách 1 bấm nút /balance qua callback_query -> chỉ thấy số dư Sheet của Khách 1 + 4 nút bấm
    cb_bal = bot.process_update(
        db,
        {
            "update_id": 95001,
            "callback_query": {
                "id": "cq_b1",
                "from": {"id": 880001, "username": "khach_mot"},
                "message": {"chat": {"id": 880001, "type": "private"}},
                "data": "/balance",
            },
        },
    )
    assert cb_bal["status"] == "processed"
    assert "KHACH_MOT" in cb_bal["text"]
    assert "2,500,000 đ" in cb_bal["text"]
    assert "2027-01-09" in cb_bal["text"]
    assert len(tg.sent_messages[-1]["reply_markup"]["inline_keyboard"]) == 3

    # 2. Khách 1 bấm /accounts -> chỉ thấy TKQC của Khách 1 (Tổng 2, LIVE 1), không thấy TK_C2_LIVE
    cb_acc = bot.process_update(
        db,
        {
            "update_id": 95002,
            "callback_query": {
                "id": "cq_a1",
                "from": {"id": 880001, "username": "khach_mot"},
                "message": {"chat": {"id": 880001, "type": "private"}},
                "data": "/accounts",
            },
        },
    )
    assert cb_acc["status"] == "processed"
    assert "TK_C1_LIVE" in cb_acc["text"]
    assert "TK_C2_LIVE" not in cb_acc["text"]

    # 3. Username của KHÁCH KHÁC trên chat của Khách 1 -> bị từ chối kèm nút /myid (chống mạo danh, D-080)
    bad_user = bot.process_update(
        db,
        {
            "update_id": 95003,
            "callback_query": {
                "id": "cq_bad",
                "from": {"id": 880001, "username": "khach_hai"},
                "message": {"chat": {"id": 880001, "type": "private"}},
                "data": "/balance",
            },
        },
    )
    assert bad_user["status"] == "rejected"
    assert tg.sent_messages[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "/myid"


def test_daily_customer_broadcast_schedule_and_idempotency(db):
    db.query(Customer).update({"is_active": False})
    db.flush()

    c1 = Customer(name="BRAND_ONE", telegram_chat_id="771001", is_active=True)
    c2 = Customer(name="BRAND_TWO", telegram_chat_id="771002", is_active=True)
    db.add_all([c1, c2])
    db.flush()

    save_daily_broadcast_config(
        db,
        {
            "enabled": True,
            "send_time": "10:00",
            "message_type": "Khuyến mãi",
            "message_template": "Chào {customer_name}, ưu đãi phí dịch vụ tháng mới!",
            "recipient_mode": "selected",
            "customer_ids": [c1.id],
        },
    )
    db.flush()

    tg = TelegramBotConnector(bot_token=None, admin_chat_id="999999")

    # Trước giờ hẹn (09:30 VN) -> waiting_schedule
    early_utc = datetime(2026, 12, 10, 9, 30, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")).astimezone(timezone.utc)
    res_early = run_daily_customer_broadcast_job(db, notifier=tg, now=early_utc)
    assert res_early["status"] == "waiting_schedule"
    assert len(tg.sent_messages) == 0

    # Đúng giờ (10:05 VN) -> chỉ gửi cho c1 (selected), render {customer_name}
    on_time_utc = datetime(2026, 12, 10, 10, 5, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")).astimezone(timezone.utc)
    res1 = run_daily_customer_broadcast_job(db, notifier=tg, now=on_time_utc)
    assert res1["status"] == "completed"
    assert res1["sent"] == 1
    assert len(tg.sent_messages) == 1
    assert tg.sent_messages[0]["chat_id"] == "771001"
    assert "BRAND_ONE" in tg.sent_messages[0]["text"]
    assert "KHUYẾN MÃI" in tg.sent_messages[0]["text"]

    # Chạy lại cùng ngày -> chống gửi trùng (skipped=1, sent=0)
    res2 = run_daily_customer_broadcast_job(db, notifier=tg, now=on_time_utc)
    assert res2["sent"] == 0
    assert res2["skipped"] == 1
    assert len(tg.sent_messages) == 1
