from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from app.core import security
from app.core.config import settings
from app.models.customer import Customer, serialize_extra_telegram_contacts
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.daily_customer_report import run_daily_customer_report_job
from app.services.dashboard import operational_dashboard
from app.services.realtime_monitor import notify_customer_ad_account_changes
from app.services.task_dispatcher import get_verified_customer


def test_operational_dashboard_uses_assigned_synced_accounts_only(db):
    via = ViaProfile(
        uid="777000111",
        profile_name="VIA Dash Test",
        profile_dir="profiles/777000111",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    db.add(via)
    db.flush()

    cust = Customer(name="DASH_ASSIGNED_CUST", fee_rate=Decimal("0.04"), is_active=True)
    db.add(cust)
    db.flush()

    acc1 = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="5500000001",
        name="TK 1",
        status_dot="LIVE",
        currency="VND",
        spend_today=60000.0,
        balance=30000.0,
        threshold_amount=120000.0,
    )
    acc2 = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="5500000002",
        name="TK 2",
        status_dot="LIVE",
        currency="VND",
        spend_today=40000.0,
        balance=20000.0,
        threshold_amount=80000.0,
    )
    acc_unassigned = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=None,
        act_id="5500000099",
        name="TK Chưa Gán",
        status_dot="LIVE",
        currency="VND",
        spend_today=999999.0,
        balance=888888.0,
        threshold_amount=777777.0,
    )
    db.add_all([acc1, acc2, acc_unassigned])
    db.commit()

    try:
        res = operational_dashboard(db)
        metrics = res["metrics"]
        assert Decimal(metrics["today_spend_by_currency"]["VND"]) == Decimal("100000")
        assert Decimal(metrics["fee_by_currency"]["VND"]) == Decimal("4000")
        assert Decimal(metrics["debt_threshold_by_currency"]["VND"]) == Decimal("50000")
        assert Decimal(metrics["threshold_limit_by_currency"]["VND"]) == Decimal("200000")
        assert "5500000099" not in {row["act_id"] for row in res["top_accounts"]}
    finally:
        db.delete(acc1)
        db.delete(acc2)
        db.delete(acc_unassigned)
        db.delete(cust)
        db.delete(via)
        db.commit()


def test_staff_auth_secret_persists_in_db_across_restarts(db, monkeypatch):
    monkeypatch.setattr(settings, "staff_auth_secret", "")
    monkeypatch.setattr(security, "_cached_db_signing_key", None)

    key1 = security._load_or_create_db_signing_key(db)
    assert len(key1) >= 32

    # Giả lập restart: xóa cache RAM, đọc lại từ DB phải ra đúng key1
    monkeypatch.setattr(security, "_cached_db_signing_key", None)
    key2 = security._load_or_create_db_signing_key(db)
    assert key2 == key1


def test_multi_telegram_customer_auth_daily_report_and_die_alert(db):
    via = ViaProfile(
        uid="777000222",
        profile_name="VIA Multi TG",
        profile_dir="profiles/777000222",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    db.add(via)
    db.flush()

    cust = Customer(
        name="MULTI_TG_CUST",
        telegram_chat_id="100111",
        telegram_username="u1",
        extra_telegram_contacts_json=serialize_extra_telegram_contacts([
            {"chat_id": "200222", "username": "@u2"},
        ]),
        is_active=True,
    )
    db.add(cust)
    db.flush()

    acc_die = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="6600000001",
        name="TK DIE MultiTG",
        status_dot="DIE",
        account_status=2,
        currency="VND",
    )
    db.add(acc_die)
    db.commit()

    try:
        # 1. Cả 2 Telegram đều xác thực được khách hàng
        assert get_verified_customer(db, "100111", "u1").id == cust.id
        assert get_verified_customer(db, "200222", "@u2").id == cust.id
        assert get_verified_customer(db, "100111", "wrong") is None

        sent_daily: list[tuple[str, str]] = []

        class FakeNotifier:
            def send_message(self, chat_id: str, text: str, parse_mode: str = "HTML", **kwargs):
                sent_daily.append((str(chat_id), text))
                return {"ok": True}

        # 2. Báo cáo ngày gửi tới cả 2 chat_id
        daily_res = run_daily_customer_report_job(
            db,
            notifier=FakeNotifier(),
            now=datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc),
            force=True,
        )
        assert daily_res["sent"] >= 2
        daily_chats = {cid for cid, _ in sent_daily}
        assert "100111" in daily_chats
        assert "200222" in daily_chats

        # 3. Cảnh báo TKQC DIE gửi tới cả 2 chat_id
        sent_alerts: list[tuple[str, str]] = []

        class FakeAlertNotifier:
            def send_message(self, chat_id: str, text: str, parse_mode: str = "HTML", **kwargs):
                sent_alerts.append((str(chat_id), text))
                return {"ok": True}

        alert_res = notify_customer_ad_account_changes(db, notifier=FakeAlertNotifier())
        assert alert_res["alerts"] >= 1
        alert_chats = {cid for cid, _ in sent_alerts}
        assert "100111" in alert_chats
        assert "200222" in alert_chats
    finally:
        db.delete(acc_die)
        db.delete(cust)
        db.delete(via)
        db.commit()
