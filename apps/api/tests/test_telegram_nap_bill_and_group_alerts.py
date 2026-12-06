"""Kiểm thử 4 tính năng Telegram nâng cao: /nap VietQR, Bill Leader Group, Cảnh báo TKQC DIE & Group Inbox."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.connectors.telegram import TelegramBotConnector
from app.models.customer import Customer
from app.models.realtime_monitor import RealtimeAlertLog
from app.models.team import Team
from app.models.telegram import TelegramBotConfig, TelegramMessage, TopupSubmission
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.app_settings import save_realtime_monitor_config
from app.services.daily_customer_report import run_daily_customer_report_job
from app.services.realtime_monitor import notify_customer_ad_account_changes
from app.services.telegram_bot import TelegramBotAgent


def test_nap_command_sends_vietqr_photo_and_trc20(db):
    tg_cfg = TelegramBotConfig(admin_chat_id="1000", allowed_chat_ids="1000", is_active=True)
    db.add(tg_cfg)
    save_realtime_monitor_config(
        db,
        {
            "usdt_trc20_address": "TTestTrc20Wallet999888777",
            "bank_bin": "VCB",
            "bank_name": "Vietcombank",
            "bank_account_number": "0123456789",
            "bank_account_holder": "CONG TY VEXTECH",
        },
    )
    cust = Customer(
        name="NAP_CLIENT",
        telegram_chat_id="66001",
        telegram_username="nap_client",
        is_active=True,
    )
    db.add(cust)
    db.commit()

    tg = TelegramBotConnector(bot_token="x", admin_chat_id="1000", allowed_chat_ids=["1000"], use_mock=True)
    agent = TelegramBotAgent(telegram_connector=tg)
    try:
        res = agent._process_update(
            db,
            {
                "update_id": 891001,
                "message": {
                    "message_id": 1,
                    "chat": {"id": 66001, "type": "private"},
                    "from": {"id": 66001, "username": "nap_client"},
                    "text": "/nap",
                },
            },
        )
        assert res is not None
        assert res["status"] == "processed"
        sent = tg.sent_messages[-1]
        assert sent["chat_id"] == 66001
        assert sent["photo"].startswith("https://img.vietqr.io/image/VCB-0123456789-compact2.png")
        assert "NAP%20NAP_CLIENT" in sent["photo"]
        assert "TTestTrc20Wallet999888777" in sent["text"]
        assert "NAP NAP_CLIENT" in sent["text"]
    finally:
        db.query(Customer).filter(Customer.id == cust.id).delete()
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()


def test_partner_leader_bill_in_group_matches_customer_and_non_leader_ignored(db):
    tg_cfg = TelegramBotConfig(admin_chat_id="1000", allowed_chat_ids="1000", is_active=True)
    db.add(tg_cfg)
    team = Team(
        name="Team Partner Group",
        group_chat_id="-100999888",
        partner_leader_ids_json='["777001", "@leader_team"]',
        is_active=True,
    )
    db.add(team)
    db.flush()
    cust = Customer(name="HUNTER", team_id=team.id, is_active=True)
    db.add(cust)
    db.commit()

    tg = TelegramBotConnector(bot_token="x", admin_chat_id="1000", allowed_chat_ids=["1000"], use_mock=True)
    agent = TelegramBotAgent(telegram_connector=tg)
    try:
        # 1. Người không phải Leader gửi ảnh trong Group -> KHÔNG tạo TopupSubmission
        non_leader_res = agent._process_update(
            db,
            {
                "update_id": 892001,
                "message": {
                    "message_id": 10,
                    "chat": {"id": -100999888, "type": "supergroup"},
                    "from": {"id": 888999, "username": "random_member"},
                    "photo": [{"file_id": "photo_rand_1"}],
                    "caption": "nap cho HUNTER 50tr",
                },
            },
        )
        # D-081: tin thường/media không phải lệnh trong nhóm -> im lặng (ignored_group_message); vẫn không tạo submission.
        assert non_leader_res is None or non_leader_res.get("status") in ("rejected", "ignored_group_message")
        assert db.query(TopupSubmission).filter(TopupSubmission.team_id == team.id).count() == 0

        # 2. Leader Team gửi ảnh bill kèm caption "nap cho HUNTER" -> tự khớp HUNTER & forward Admin
        leader_res = agent._process_update(
            db,
            {
                "update_id": 892002,
                "message": {
                    "message_id": 11,
                    "chat": {"id": -100999888, "type": "supergroup"},
                    "from": {"id": 777001, "username": "leader_team"},
                    "photo": [{"file_id": "photo_bill_123"}],
                    "caption": "nap cho HUNTER 50tr",
                },
            },
        )
        assert leader_res is not None
        assert leader_res["status"] == "processed"
        sub_id = leader_res["submission_id"]
        sub = db.get(TopupSubmission, sub_id)
        assert sub is not None
        assert sub.customer_id == cust.id
        assert sub.status == "PENDING"
        assert sub.telegram_file_id == "photo_bill_123"

        # Kiểm tra đã reply group và forward Admin kèm 2 nút duyệt
        admin_msgs = [
            m for m in tg.sent_messages
            if str(m["chat_id"]) == "1000" and m.get("photo") == "photo_bill_123"
        ]
        assert len(admin_msgs) == 1
        assert admin_msgs[0]["photo"] == "photo_bill_123"
        assert "HUNTER" in admin_msgs[0]["text"]
        btns = admin_msgs[0]["reply_markup"]["inline_keyboard"][0]
        assert btns[0]["callback_data"] == f"bill_approve:{sub_id}"
        assert btns[1]["callback_data"] == f"bill_reject:{sub_id}"

        # 3. Admin bấm nút Duyệt -> APPROVED + báo vào Group
        cb_res = agent._process_update(
            db,
            {
                "update_id": 892003,
                "callback_query": {
                    "id": "cb_bill_1",
                    "from": {"id": 1000, "username": "admin"},
                    "message": {"chat": {"id": 1000, "type": "private"}},
                    "data": f"bill_approve:{sub_id}",
                },
            },
        )
        assert cb_res is not None
        assert cb_res["status"] == "processed"
        db.refresh(sub)
        assert sub.status == "APPROVED"

        # 4. /myid trong Group vẫn bị bỏ qua hoàn toàn
        myid_grp = agent._process_update(
            db,
            {
                "update_id": 892004,
                "message": {
                    "message_id": 12,
                    "chat": {"id": -100999888, "type": "supergroup"},
                    "from": {"id": 777001, "username": "leader_team"},
                    "text": "/myid",
                },
            },
        )
        assert myid_grp is None

        # 5. Yêu cầu text trong Group -> lưu vào TelegramMessage Inbox
        inbox_res = agent._process_update(
            db,
            {
                "update_id": 892005,
                "message": {
                    "message_id": 13,
                    "chat": {"id": -100999888, "type": "supergroup"},
                    "from": {"id": 888999, "username": "random_member", "first_name": "Nam"},
                    "text": "@bot hỗ trợ mở thêm TKQC cho HUNTER",
                },
            },
        )
        assert inbox_res is not None
        assert inbox_res["inbox_saved"] is True
        saved_msg = db.query(TelegramMessage).filter(TelegramMessage.chat_id == "-100999888").first()
        assert saved_msg is not None
        assert "HUNTER" in saved_msg.text
    finally:
        db.query(TelegramMessage).filter(TelegramMessage.chat_id == "-100999888").delete()
        db.query(TopupSubmission).filter(TopupSubmission.team_id == team.id).delete()
        db.query(Customer).filter(Customer.id == cust.id).delete()
        db.query(Team).filter(Team.id == team.id).delete()
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()


def test_customer_ad_account_die_alert_once_and_no_daily_report_in_group(db):
    db.query(Customer).update({"is_active": False})
    db.flush()

    now_vn = datetime(2026, 12, 1, 10, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    now_utc = now_vn.astimezone(timezone.utc)

    via = ViaProfile(
        uid="8999000111",
        profile_name="VIA ALERT TEST",
        profile_dir="via_alert_dir",
        user_agent="Mozilla/5.0",
        encrypted_credentials="fixture_enc",
    )
    db.add(via)
    db.flush()

    # Khách có chat riêng + group riêng để kiểm chứng báo cáo ngày chỉ đi chat riêng (không đi group)
    cust_priv = Customer(
        name="ALERT_CUST_PRIV",
        telegram_chat_id="66009",
        telegram_username="alert_cust_priv",
        is_active=True,
    )
    cust_grp_only = Customer(
        name="ALERT_CUST_GRP",
        telegram_chat_id="-100777666",
        telegram_username="alert_cust_grp",
        is_active=True,
    )
    db.add_all([cust_priv, cust_grp_only])
    db.flush()

    acc = SyncedAdAccount(
        via_profile_id=via.id,
        act_id="999888777",
        name="TK ALERT DIE",
        account_status=2,
        status_dot="DIE",
        customer_id=cust_priv.id,
    )
    db.add(acc)
    db.commit()

    tg = TelegramBotConnector(bot_token="x", admin_chat_id="1000", allowed_chat_ids=["1000"], use_mock=True)
    try:
        res1 = notify_customer_ad_account_changes(db, notifier=tg, now=now_utc)
        assert res1["alerts"] == 1
        assert len(tg.sent_messages) == 1
        assert str(tg.sent_messages[0]["chat_id"]) == "66009"
        assert "999888777" in tg.sent_messages[0]["text"]
        assert "act_999888777" not in tg.sent_messages[0]["text"]
        assert "Vô hiệu hóa (Disabled)" in tg.sent_messages[0]["text"]
        assert "giờ VN" in tg.sent_messages[0]["text"]
        assert "CSKH" in tg.sent_messages[0]["text"]

        # Chạy lần 2 cùng ngày -> không spam
        res2 = notify_customer_ad_account_changes(db, notifier=tg, now=now_utc)
        assert res2["alerts"] == 0
        assert len(tg.sent_messages) == 1

        # Báo cáo ngày không gửi vào group (-100777666)
        tg.sent_messages.clear()
        daily_res = run_daily_customer_report_job(db, notifier=tg, now=now_utc, sync_sheet=False)
        for sent in tg.sent_messages:
            assert not str(sent["chat_id"]).startswith("-")
    finally:
        db.query(RealtimeAlertLog).filter(RealtimeAlertLog.customer_id == cust_priv.id).delete()
        db.query(SyncedAdAccount).filter(SyncedAdAccount.id == acc.id).delete()
        db.query(ViaProfile).filter(ViaProfile.id == via.id).delete()
        db.query(Customer).filter(Customer.id.in_([cust_priv.id, cust_grp_only.id])).delete()
        db.commit()
