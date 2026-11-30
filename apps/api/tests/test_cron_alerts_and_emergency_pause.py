"""Kiểm thử Cron tùy chỉnh, nhắc nạp TRC20/Bank (chỉ private), bỏ /myid ở group, và /stopads 2 bước."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

from app.api.v1.telegram_bot import sync_private_commands
from app.connectors.telegram import TelegramBotConnector
from app.models.ad_account import AdAccount
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.models.spend import SpendSnapshot
from app.models.telegram import TelegramBotConfig
from app.services.app_settings import get_realtime_monitor_config, save_realtime_monitor_config
from app.services.realtime_monitor import check_customer_budget_alerts
from app.services.telegram_bot import TelegramBotAgent


def test_cron_config_save_and_budget_alert_private_only_with_trc20_and_bank(db):
    now = datetime(2027, 3, 6, 8, 0, tzinfo=timezone.utc)  # 15:00 VN
    saved = save_realtime_monitor_config(
        db,
        {
            "usdt_trc20_address": "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE",
            "bank_name": "Techcombank",
            "bank_account_number": "1903888999000",
            "bank_account_holder": "CONG TY ADS OS",
            "bank_transfer_note": "NAP ADS",
            "cron_enabled": True,
            "cron_interval_minutes": 10,
            "cron_active_start": "07:00",
            "cron_active_end": "23:59",
        },
    )
    db.flush()
    assert saved["cron_interval_minutes"] == 10
    loaded = get_realtime_monitor_config(db)
    assert loaded["usdt_trc20_address"] == "TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE"

    # Khách A: chat riêng (private, chat_id dương)
    cust_private = Customer(
        name="KHACH_PRIVATE",
        telegram_chat_id="555001",
        telegram_username="khach_private",
        fee_rate=Decimal("0.04"),
        budget_alert_threshold_vnd=Decimal("500000"),
        is_active=True,
    )
    # Khách B: chat_id âm (group) -> tuyệt đối không gửi vào group
    cust_group = Customer(
        name="KHACH_GROUP",
        telegram_chat_id="-100777888",
        telegram_username="khach_group",
        fee_rate=Decimal("0.04"),
        budget_alert_threshold_vnd=Decimal("500000"),
        is_active=True,
    )
    db.add_all([cust_private, cust_group])
    db.flush()

    src = SheetReportSource(
        period="2027-03",
        spreadsheet_id="sheet_cron_1",
        name="T03/2027",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.flush()

    db.add_all([
        SheetReportCustomerLink(source_id=src.id, customer_id=cust_private.id, sheet_id=201, source_title="A", active=True),
        SheetReportCustomerLink(source_id=src.id, customer_id=cust_group.id, sheet_id=202, source_title="B", active=True),
        SheetReportSnapshot(
            source_id=src.id,
            read_at=now,
            mapping_version="v1",
            mapping_config={},
            quality="GOOD",
            report={
                "customers": [
                    {"sheet_id": 201, "balance_vnd": "200000"},
                    {"sheet_id": 202, "balance_vnd": "200000"},
                ]
            },
        ),
    ])
    db.flush()

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="admin_999")
    res = check_customer_budget_alerts(db, notifier=notifier, now=now)
    assert res["alerted"] == 2

    # Tin nhắn tới khách private chứa ví TRC20 bọc <code> và thông tin Bank
    private_msgs = [m for m in notifier.sent_messages if m["chat_id"] == "555001"]
    assert len(private_msgs) == 1
    assert "<code>TQn9Y2khEsLJW1ChVWFMSMeRDow5KcbLSE</code>" in private_msgs[0]["text"]
    assert "Techcombank" in private_msgs[0]["text"]
    assert "<code>1903888999000</code>" in private_msgs[0]["text"]

    # Không gửi vào group chat (-100777888)
    group_msgs = [m for m in notifier.sent_messages if m["chat_id"] == "-100777888"]
    assert len(group_msgs) == 0


def test_myid_blocked_in_group_and_allowed_in_private_and_commands_sync(db, monkeypatch):
    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="admin_999")
    bot = TelegramBotAgent(telegram_connector=notifier)

    # 1. /myid trong group -> bỏ qua hoàn toàn
    res_group = bot.process_update(
        db,
        {
            "update_id": 80001,
            "message": {
                "chat": {"id": -100123456, "type": "group"},
                "from": {"id": 111, "username": "user1"},
                "text": "/myid",
            },
        },
    )
    assert res_group is None
    assert len(notifier.sent_messages) == 0

    # 2. /myid trong supergroup -> bỏ qua hoàn toàn
    res_super = bot.process_update(
        db,
        {
            "update_id": 80002,
            "message": {
                "chat": {"id": -100123456, "type": "supergroup"},
                "from": {"id": 111, "username": "user1"},
                "text": "/myid@MyAdsBot",
            },
        },
    )
    assert res_super is None
    assert len(notifier.sent_messages) == 0

    # 3. /myid trong private -> hoạt động bình thường
    res_priv = bot.process_update(
        db,
        {
            "update_id": 80003,
            "message": {
                "chat": {"id": 111, "type": "private"},
                "from": {"id": 111, "username": "user1"},
                "text": "/myid",
            },
        },
    )
    assert res_priv["status"] == "processed"
    assert len(notifier.sent_messages) == 1

    # 4. sync_private_commands xóa sạch all_group_chats và default, chỉ giữ ở all_private_chats
    fake_conn = MagicMock()
    fake_conn.admin_chat_id = "admin_999"
    fake_conn.allowed_chat_ids = set()
    monkeypatch.setattr("app.api.v1.telegram_bot.get_configured_telegram_connector", lambda _db: fake_conn)
    sync_private_commands(db=db)
    deleted_scopes = [call.kwargs.get("scope") for call in fake_conn.delete_my_commands.call_args_list]
    assert {"type": "all_group_chats"} in deleted_scopes
    assert {"type": "default"} in deleted_scopes
    private_cmds = [c["command"] for c in fake_conn.set_private_commands.call_args.args[0]]
    assert "myid" in private_cmds
    assert "stopads" in private_cmds


def test_customer_stopads_two_step_pauses_only_own_campaigns_and_notifies_admin(db):
    cust_a = Customer(
        name="CUST_A",
        telegram_chat_id="333001",
        telegram_username="cust_a",
        is_active=True,
    )
    cust_b = Customer(
        name="CUST_B",
        telegram_chat_id="333002",
        telegram_username="cust_b",
        is_active=True,
    )
    db.add_all([cust_a, cust_b])
    db.flush()

    acc = AdAccount(meta_ad_account_id="act_999000111", name="TK SHARED", timezone_name="Asia/Ho_Chi_Minh")
    db.add(acc)
    db.flush()

    camp_a1 = Campaign(
        meta_campaign_id="camp_a_1",
        ad_account_id=acc.id,
        customer_id=cust_a.id,
        name="A_CAMP_1",
        recognition_status=RECOGNITION_CONFIRMED,
        meta_status="ACTIVE",
    )
    camp_a2 = Campaign(
        meta_campaign_id="camp_a_2",
        ad_account_id=acc.id,
        customer_id=cust_a.id,
        name="A_CAMP_2",
        recognition_status=RECOGNITION_CONFIRMED,
        meta_status="ACTIVE",
    )
    camp_b1 = Campaign(
        meta_campaign_id="camp_b_1",
        ad_account_id=acc.id,
        customer_id=cust_b.id,
        name="B_CAMP_1",
        recognition_status=RECOGNITION_CONFIRMED,
        meta_status="ACTIVE",
    )
    db.add_all([camp_a1, camp_a2, camp_b1])
    db.add(TelegramBotConfig(admin_chat_id="admin_999", allowed_chat_ids="admin_999", is_active=True))
    db.flush()

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="admin_999")
    mock_meta = MagicMock()
    mock_meta.update_campaign_status.return_value = {"success": True}
    bot = TelegramBotAgent(telegram_connector=notifier, meta_connector=mock_meta)

    # /stopads trong group bị từ chối
    rej_group = bot.process_update(
        db,
        {
            "update_id": 81001,
            "message": {
                "chat": {"id": -100555, "type": "group"},
                "from": {"id": 333001, "username": "cust_a"},
                "text": "/stopads",
            },
        },
    )
    assert rej_group["status"] == "rejected"

    # Bước 1: Khách A gõ /stopads ở chat riêng -> nhận tin xác nhận 2 nút
    step1 = bot.process_update(
        db,
        {
            "update_id": 81002,
            "message": {
                "chat": {"id": 333001, "type": "private"},
                "from": {"id": 333001, "username": "cust_a"},
                "text": "/stopads",
            },
        },
    )
    assert step1["status"] == "processed"
    assert "2" in step1["text"]
    confirm_msg = notifier.sent_messages[-1]
    assert confirm_msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"stopads_confirm:{cust_a.id}"

    # Bước 2: Khách A bấm xác nhận -> chỉ tắt 2 camp của Khách A, không đụng camp Khách B, báo Admin
    step2 = bot.process_update(
        db,
        {
            "update_id": 81003,
            "callback_query": {
                "id": "cq_stop_1",
                "from": {"id": 333001, "username": "cust_a"},
                "message": {"chat": {"id": 333001, "type": "private"}},
                "data": f"stopads_confirm:{cust_a.id}",
            },
        },
    )
    assert step2["status"] == "processed"
    paused_ids = {call.args[0] for call in mock_meta.update_campaign_status.call_args_list}
    assert paused_ids == {"camp_a_1", "camp_a_2"}
    db.refresh(camp_a1)
    db.refresh(camp_a2)
    db.refresh(camp_b1)
    assert camp_a1.meta_status == "PAUSED"
    assert camp_a2.meta_status == "PAUSED"
    assert camp_b1.meta_status == "ACTIVE"
    assert any(m["chat_id"] == "admin_999" and "CUST_A" in m["text"] for m in notifier.sent_messages)
