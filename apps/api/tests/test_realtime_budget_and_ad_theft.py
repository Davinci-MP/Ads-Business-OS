"""Kiểm thử giám sát realtime: cảnh báo hết/sắp hết ngân sách & phát hiện campaign mới / set trộm ads."""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock

from sqlalchemy import select

from app.connectors.telegram import TelegramBotConnector
from app.models.ad_account import AdAccount, AdAccountAssignment
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.realtime_monitor import CustomerAdHabitProfile, RealtimeAlertLog
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.models.spend import SpendSnapshot
from app.models.telegram import TelegramBotConfig
from app.services.realtime_monitor import (
    check_customer_budget_alerts,
    detect_new_campaigns_and_anomalies,
)
from app.services.telegram_bot import TelegramBotAgent


def test_budget_alert_sends_once_per_day_no_spam(db):
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)  # 17:00 VN
    cust = Customer(
        name="XINZHAO",
        telegram_chat_id="900111",
        telegram_username="xinzhao_client",
        fee_rate=Decimal("0.04"),
        budget_alert_threshold_vnd=Decimal("500000"),
        is_active=True,
    )
    db.add(cust)
    db.flush()

    acc = AdAccount(
        meta_ad_account_id="act_888999000",
        name="TK XINZHAO",
        timezone_name="Asia/Ho_Chi_Minh",
    )
    db.add(acc)
    db.flush()

    camp = Campaign(
        meta_campaign_id="camp_xz_1",
        ad_account_id=acc.id,
        customer_id=cust.id,
        name="XINZHAO_SALE_12",
        recognition_status=RECOGNITION_CONFIRMED,
        meta_status="ACTIVE",
        created_at=now,
    )
    db.add(camp)
    db.flush()

    # Checkpoint 09:00 VN = 02:00 UTC
    db.add(
        SpendSnapshot(
            campaign_id=camp.id,
            snapshot_at=datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc),
            spend_amount=Decimal("1000000"),
            currency="VND",
            source="META_API",
            is_checkpoint_9h=True,
            data_status="VERIFIED",
        )
    )
    # Current spend = 1,600,000 -> drift = 600,000 -> +4% fee = 624,000
    db.add(
        SpendSnapshot(
            campaign_id=camp.id,
            snapshot_at=now,
            spend_amount=Decimal("1600000"),
            currency="VND",
            source="META_API",
            is_checkpoint_9h=False,
            data_status="VERIFIED",
        )
    )

    src = SheetReportSource(
        period="2026-12",
        spreadsheet_id="sheet_rt_test_1",
        name="Tháng 12/2026",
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
            customer_id=cust.id,
            sheet_id=101,
            source_title="XINZHAO",
            active=True,
        )
    )
    db.add(
        SheetReportSnapshot(
            source_id=src.id,
            read_at=now,
            mapping_version="v1",
            mapping_config={},
            quality="GOOD",
            report={
                "customers": [
                    {
                        "sheet_id": 101,
                        "sheet_name": "XINZHAO",
                        "balance_vnd": "1000000",  # 1,000,000 - 624,000 = 376,000 <= 500,000
                    }
                ]
            },
        )
    )
    db.flush()

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="admin_999")
    res1 = check_customer_budget_alerts(db, notifier=notifier, now=now)
    assert res1["alerted"] == 1
    assert res1["skipped"] == 0
    # 1 tin nhắn tới Admin + 1 tin nhắn tới Khách hàng
    assert len(notifier.sent_messages) == 2
    assert any(m["chat_id"] == "admin_999" and "XINZHAO" in m["text"] for m in notifier.sent_messages)
    assert any(m["chat_id"] == "900111" and "376,000 đ" in m["text"] for m in notifier.sent_messages)

    # Gọi lần 2 cùng ngày -> chống spam, không gửi lại
    res2 = check_customer_budget_alerts(db, notifier=notifier, now=now)
    assert res2["alerted"] == 0
    assert res2["skipped"] == 1
    assert len(notifier.sent_messages) == 2


def test_new_campaign_alert_and_initial_baseline_skipped(db):
    now = datetime(2026, 12, 5, 4, 0, tzinfo=timezone.utc)  # 11:00 VN
    cust = Customer(name="ALPHA_BRAND", is_active=True)
    db.add(cust)
    db.flush()

    acc = AdAccount(
        meta_ad_account_id="act_111222333",
        name="TK ALPHA",
        timezone_name="Asia/Ho_Chi_Minh",
    )
    db.add(acc)
    db.flush()

    baseline_camp = Campaign(
        meta_campaign_id="camp_base_1",
        ad_account_id=acc.id,
        customer_id=cust.id,
        name="ALPHA_MESS_01",
        recognition_status=RECOGNITION_CONFIRMED,
        meta_status="ACTIVE",
        created_at=now,
    )
    db.add(baseline_camp)
    db.flush()

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="admin_999")
    # Lần sync đầu tiên (had_existing_campaigns=False) -> học thói quen, KHÔNG báo giả
    res_base = detect_new_campaigns_and_anomalies(
        db, [(baseline_camp, acc, False)], notifier=notifier, now=now
    )
    assert res_base["baseline_learned"] == 1
    assert res_base["alerted"] == 0
    assert len(notifier.sent_messages) == 0

    # Lần sync sau (had_existing_campaigns=True) có camp mới -> báo Admin đủ tên khách, TKQC, tên camp
    new_camp = Campaign(
        meta_campaign_id="camp_new_2",
        ad_account_id=acc.id,
        customer_id=cust.id,
        name="ALPHA_MESS_02",
        recognition_status=RECOGNITION_CONFIRMED,
        meta_status="ACTIVE",
        created_at=now,
    )
    db.add(new_camp)
    db.flush()

    res_new = detect_new_campaigns_and_anomalies(
        db, [(new_camp, acc, True)], notifier=notifier, now=now
    )
    assert res_new["alerted"] == 1
    assert res_new["suspicious"] == 0
    assert len(notifier.sent_messages) == 1
    sent = notifier.sent_messages[0]
    assert "ALPHA_BRAND" in sent["text"]
    assert "act_111222333" in sent["text"]
    assert "ALPHA_MESS_02" in sent["text"]
    assert "reply_markup" in sent


def test_suspicious_off_hours_and_unknown_name_triggers_theft_flag_and_callbacks(db):
    cust = Customer(name="VIP_STORE", is_active=True)
    db.add(cust)
    db.flush()

    acc = AdAccount(
        meta_ad_account_id="act_555666777",
        name="TK VIP",
        timezone_name="Asia/Ho_Chi_Minh",
    )
    db.add(acc)
    db.flush()

    # Tạo hồ sơ thói quen >= 5 camp trong khung 09:00–21:00 VN với từ khóa quen thuộc
    profile = CustomerAdHabitProfile(
        customer_id=cust.id,
        usual_hours_json=[9, 10, 14, 18, 21],
        known_name_tokens_json=["vipstore", "sale", "tet"],
        sample_count=5,
        baseline_initialized=True,
    )
    db.add(profile)

    # Camp tạo lúc 03:00 sáng VN (= 20:00 UTC hôm trước) với tên lạ
    odd_hour_utc = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
    suspicious_camp = Campaign(
        meta_campaign_id="camp_theft_999",
        ad_account_id=acc.id,
        customer_id=cust.id,
        name="Crypto_AirDrop_Steal",
        recognition_status=RECOGNITION_CONFIRMED,
        meta_status="ACTIVE",
        created_at=odd_hour_utc,
    )
    db.add(suspicious_camp)
    db.flush()

    notifier = TelegramBotConnector(bot_token=None, admin_chat_id="admin_999")
    res = detect_new_campaigns_and_anomalies(
        db, [(suspicious_camp, acc, True)], notifier=notifier, now=odd_hour_utc
    )
    assert res["alerted"] == 1
    assert res["suspicious"] == 1
    msg_text = notifier.sent_messages[0]["text"]
    assert "NGHI NGỜ SET TRỘM" in msg_text
    assert "03:00" in msg_text
    assert "trái giờ" in msg_text
    assert "tên lạ" in msg_text

    # Cấu hình Admin chat trong TelegramBotConfig để kiểm tra callback
    db.add(
        TelegramBotConfig(
            admin_chat_id="admin_999",
            allowed_chat_ids="admin_999",
            is_active=True,
        )
    )
    db.flush()

    mock_meta = MagicMock()
    mock_meta.update_campaign_status.return_value = {"success": True}
    bot = TelegramBotAgent(telegram_connector=notifier, meta_connector=mock_meta)

    # 1. Admin bấm "✅ Chính chủ" -> cập nhật thói quen giờ 3h & token mới
    cb_ok = bot.process_update(
        db,
        {
            "update_id": 70001,
            "callback_query": {
                "id": "cq_1",
                "from": {"id": "admin_999", "username": "boss"},
                "message": {"chat": {"id": "admin_999"}},
                "data": "camp_ok:camp_theft_999",
            },
        },
    )
    assert cb_ok["status"] == "processed"
    db.refresh(profile)
    assert 3 in profile.usual_hours_json
    assert "crypto" in profile.known_name_tokens_json

    log = db.scalar(
        select(RealtimeAlertLog).where(RealtimeAlertLog.idempotency_key == "campaign:camp_theft_999")
    )
    assert log.resolved_status == "CONFIRMED_OWNER"

    # 2. Admin bấm "⏸️ Tạm dừng Campaign ngay" -> gọi Meta API PAUSED
    cb_pause = bot.process_update(
        db,
        {
            "update_id": 70002,
            "callback_query": {
                "id": "cq_2",
                "from": {"id": "admin_999", "username": "boss"},
                "message": {"chat": {"id": "admin_999"}},
                "data": "camp_pause:camp_theft_999",
            },
        },
    )
    assert cb_pause["status"] == "processed"
    mock_meta.update_campaign_status.assert_called_once_with("camp_theft_999", "PAUSED")
    db.refresh(suspicious_camp)
    assert suspicious_camp.meta_status == "PAUSED"
