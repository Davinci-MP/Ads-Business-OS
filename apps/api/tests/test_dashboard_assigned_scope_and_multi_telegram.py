from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import pytest

pytestmark = pytest.mark.usefixtures("isolated_dashboard_customers")
from sqlalchemy import select
from app.core.meta_dates import vn_now

from app.core import security
from app.core.config import settings
from app.models.customer import Customer, serialize_extra_telegram_contacts
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.daily_customer_report import run_daily_customer_report_job
from app.services.dashboard import operational_dashboard
from app.services.realtime_monitor import notify_customer_ad_account_changes
from app.services.task_dispatcher import get_verified_customer
from app.services.via_manager import upsert_daily_account_snapshot
from app.models import Campaign, SpendSnapshot, AdAccount


def _daily_insight(spend):
    day = vn_now().date().isoformat()
    return {"data": [{"spend": spend, "date_start": day, "date_stop": day}]}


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
    for account in (acc1, acc2):
        upsert_daily_account_snapshot(db, account, vn_now().date(), Decimal(str(account.spend_today)))
        account.last_report_synced_at = datetime.now(timezone.utc)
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
        camp_ids = db.scalars(select(Campaign.id).where(Campaign.customer_id == cust.id)).all()
        db.query(SpendSnapshot).filter(SpendSnapshot.campaign_id.in_(camp_ids)).delete(synchronize_session=False)
        db.query(Campaign).filter(Campaign.id.in_(camp_ids)).delete(synchronize_session=False)
        db.query(AdAccount).filter(AdAccount.meta_ad_account_id.in_(["act_5500000001", "act_5500000002"])).delete(synchronize_session=False)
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


def test_multi_telegram_customer_auth_daily_report_and_die_alert(db, monkeypatch):
    from app.services import customer_sheets
    monkeypatch.setattr(customer_sheets, "read_customer_direct_sheet_tab", lambda *args, **kwargs: {
        "tab": {"tab_source_totals": {"spend_vnd": {"value": "0"}, "current_balance": {"value": "0"}}},
    })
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
        public_sheet_url="https://docs.google.com/spreadsheets/d/MULTI_TG_FIXTURE/edit#gid=0",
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
        # D-080: chat_id là khóa định danh -> username lạ (không thuộc khách nào) vẫn nhận theo chat_id
        assert get_verified_customer(db, "100111", "wrong").id == cust.id
        # nhưng chat_id chưa đăng ký thì không nhận, dù username đúng (chống dùng username người khác từ máy lạ)
        assert get_verified_customer(db, "900999", "u1") is None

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


def test_operational_dashboard_selected_date_and_ui_preferences(db):
    from datetime import date, datetime, timezone
    from decimal import Decimal
    from fastapi.testclient import TestClient
    from app.core.security import get_current_staff
    from app.db import get_db
    from app.main import app
    from app.models import AdAccount, Campaign, SpendSnapshot, StaffUser
    from app.models.campaign import RECOGNITION_CONFIRMED
    from app.models.spend import DATA_VERIFIED, SOURCE_META_API
    from app.models.via import SyncedAdAccount, ViaProfile

    via = ViaProfile(
        uid="via_hist_01",
        profile_name="VIA Hist",
        profile_dir="profiles/via_hist_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(name="Cust Hist", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.flush()

    ad_acc = AdAccount(
        meta_ad_account_id="act_9300000001",
        name="TK Hist",
        timezone_name="Asia/Ho_Chi_Minh",
    )
    db.add(ad_acc)
    db.flush()

    acc = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="9300000001",
        name="TK Hist",
        account_status=1,
        status_dot="LIVE",
        currency="USD",
        balance=Decimal("50.00"),
        spend_today=Decimal("99.00"),
        threshold_amount=Decimal("200.00"),
    )
    camp = Campaign(
        meta_campaign_id="camp_hist_9300000001",
        name="Camp Hist",
        ad_account_id=ad_acc.id,
        customer_id=cust.id,
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_start=date(2026, 11, 28),
        report_period_end=date(2026, 11, 28),
    )
    db.add_all([acc, camp])
    db.flush()

    snap = SpendSnapshot(
        campaign_id=camp.id,
        snapshot_at=datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc),
        currency="USD",
        spend_amount=Decimal("15.00"),
        source=SOURCE_META_API,
        data_status=DATA_VERIFIED,
    )
    db.add(snap)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        res = client.get("/api/v1/dashboard/operational?date=2026-11-28")
        assert res.status_code == 200
        body = res.json()
        assert body["selected_date"] == "2026-11-28"
        assert Decimal(body["metrics"]["today_spend_by_currency"]["USD"]) == Decimal("15.00")
        assert "USD" in body["metrics"]["total_balance_by_currency"]
        assert "USD" in body["metrics"]["total_threshold_by_currency"]
        debt_row = next((r for r in body["debt_threshold_accounts"] if r["meta_ad_account_id"] == "9300000001"), None)
        assert debt_row is not None
        assert "act_" not in debt_row["meta_ad_account_id"]
        assert Decimal(debt_row["threshold_amount"]) == Decimal("200.00")

        put_res = client.put(
            "/api/v1/preferences/ui",
            json={
                "display_currency": "USD",
                "dashboard_date": "2026-11-28",
                "customers_month": "2026-11",
                "fx_rates": {"USD": 25500},
            },
        )
        assert put_res.status_code == 200
        get_res = client.get("/api/v1/preferences/ui")
        assert get_res.status_code == 200
        prefs = get_res.json()
        assert prefs["display_currency"] == "USD"
        assert prefs["dashboard_date"] == "2026-11-28"
        assert prefs["customers_month"] == "2026-11"
        assert prefs["fx_rates"]["USD"] == 25500
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.delete(snap)
        db.delete(camp)
        db.delete(acc)
        db.delete(ad_acc)
        db.delete(cust)
        db.delete(via)
        db.commit()


def test_threshold_preserved_when_fallback_zero_and_batch_updates_threshold(db, monkeypatch):
    from app.connectors.meta import MetaAdsConnector
    from app.models.via import SyncedAdAccount, ViaProfile
    from app.services.via_manager import ingest_extension_payload, sync_assigned_live_accounts_batch_insights

    via = ViaProfile(
        uid="via_thresh_01",
        profile_name="VIA Thresh",
        profile_dir="profiles/via_thresh_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(name="Cust Thresh", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.flush()

    acc = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="9911000001",
        name="TK Thresh",
        account_status=1,
        status_dot="LIVE",
        currency="VND",
        balance=1000000.0,
        threshold=5346000.0,
        threshold_amount=5346000.0,
    )
    db.add(acc)
    db.commit()

    # 1. Fallback payload với threshold=0 không được ghi đè mất 5346000
    ingest_extension_payload(
        db,
        {
            "uid": "via_thresh_01",
            "ad_accounts": [
                {
                    "act_id": "9911000001",
                    "name": "TK Thresh",
                    "account_status": 1,
                    "currency": "VND",
                    "balance": 1200000.0,
                    "threshold": 0,
                    "threshold_amount": 0,
                }
            ],
        },
        default_customer_id=cust.id,
    )
    db.refresh(acc)
    assert acc.threshold_amount == 5346000.0
    assert acc.balance == 1200000.0

    # 2. Batch insights trả về adspaymentcycle.data[0].threshold_amount -> cập nhật ngưỡng mới
    conn = MetaAdsConnector(access_token="fake_tok", use_mock=False)
    monkeypatch.setattr(
        conn,
        "_graph_get_object",
        lambda path, params=None: {
            "act_9911000001": {
                "currency": "VND",
                "balance": "1500000",
                "adspaymentcycle": {"data": [{"threshold_amount": "7500000"}]},
                "insights": _daily_insight("250000"),
            }
        },
    )
    sync_assigned_live_accounts_batch_insights(db, connector=conn)
    db.refresh(acc)
    assert acc.threshold_amount == 7500000.0
    assert acc.balance == 1500000.0

    acc.customer_id = None
    cust.is_active = False
    db.commit()


def test_batch_insights_resilient_when_one_account_raises_meta_400_and_refresh_returns_200(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app.connectors.meta import MetaAdsConnector, MetaAPIError
    from app.core.security import get_current_staff
    from app.db import get_db
    from app.main import app
    from app.models import StaffUser
    from app.models.via import SyncedAdAccount, ViaProfile

    via = ViaProfile(
        uid="via_resilient_01",
        profile_name="VIA Resilient",
        profile_dir="profiles/via_resilient_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(name="Cust Resilient", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.flush()

    a1 = SyncedAdAccount(via_profile_id=via.id, customer_id=cust.id, act_id="9933000001", name="TK OK 1", account_status=1, status_dot="LIVE", currency="VND")
    a2 = SyncedAdAccount(via_profile_id=via.id, customer_id=cust.id, act_id="9933000002", name="TK ERR 2", account_status=1, status_dot="LIVE", currency="VND")
    a3 = SyncedAdAccount(via_profile_id=via.id, customer_id=cust.id, act_id="9933000003", name="TK OK 3", account_status=1, status_dot="LIVE", currency="VND")
    db.add_all([a1, a2, a3])
    db.commit()

    conn = MetaAdsConnector(access_token="fake_tok", use_mock=False)

    def fake_graph_get_object(path, params=None):
        if path == "":
            raise MetaAPIError("Batch failed", status_code=400, error_code=100)
        if path == "act_9933000002":
            raise MetaAPIError("No permission", status_code=400, error_code=200)
        if path == "act_9933000001":
            return {"currency": "VND", "balance": "50000", "insights": _daily_insight("120000")}
        if path == "act_9933000003":
            return {"currency": "VND", "balance": "70000", "insights": _daily_insight("230000")}
        return {}

    monkeypatch.setattr(conn, "_graph_get_object", fake_graph_get_object)
    monkeypatch.setattr("app.services.meta_tokens.build_job_connector", lambda s: conn)

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        res = client.post("/api/v1/dashboard/refresh-live-spend")
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is False
        assert body["updated_count"] >= 2
        assert body["failed_count"] >= 1

        db.refresh(a1)
        db.refresh(a3)
        assert a1.spend_today == 120000.0
        assert a3.spend_today == 230000.0
        client.close()
    finally:
        app.dependency_overrides.clear()
        a1.customer_id = None
        a2.customer_id = None
        a3.customer_id = None
        cust.is_active = False
        db.commit()


def test_preferences_ui_auth_isolation_and_fx_owner_only(db):
    from fastapi.testclient import TestClient
    from app.core.security import get_current_staff
    from app.db import get_db
    from app.main import app
    from app.models import StaffUser

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        # 1. Không có auth -> 401/403
        unauth_res = client.put("/api/v1/preferences/ui", json={"customers_month": "2026-10"})
        assert unauth_res.status_code in (401, 403)

        # 2. 2 user khác nhau lưu customers_month không đè nhau
        user_a = StaffUser(id=101, username="staff_a", role="STAFF", is_active=True)
        user_b = StaffUser(id=102, username="staff_b", role="STAFF", is_active=True)

        app.dependency_overrides[get_current_staff] = lambda: user_a
        assert client.put("/api/v1/preferences/ui", json={"customers_month": "2026-11"}).status_code == 200
        # Staff thường gửi fx_rates -> bị từ chối 403
        assert client.put("/api/v1/preferences/ui", json={"fx_rates": {"USD": 99999}}).status_code == 403

        app.dependency_overrides[get_current_staff] = lambda: user_b
        assert client.put("/api/v1/preferences/ui", json={"customers_month": "2026-12"}).status_code == 200
        assert client.get("/api/v1/preferences/ui").json()["customers_month"] == "2026-12"

        app.dependency_overrides[get_current_staff] = lambda: user_a
        assert client.get("/api/v1/preferences/ui").json()["customers_month"] == "2026-11"
        client.close()
    finally:
        app.dependency_overrides.clear()


def test_extension_bridge_sync_to_operational_dashboard_today(db):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.models.via import SyncedAdAccount, ViaProfile
    from app.services.via_manager import ingest_extension_payload

    via = ViaProfile(
        uid="via_e2e_today_01",
        profile_name="VIA E2E Today",
        profile_dir="profiles/via_e2e_today_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(name="Cust E2E Today", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.commit()

    ingest_extension_payload(
        db,
        {
            "fb_uid": "via_e2e_today_01",
            "ad_accounts": [
                {
                    "act_id": "9922000001",
                    "name": "TK E2E Today",
                    "account_status": 1,
                    "currency": "VND",
                    "spend_today": 350000.0,
                    "spend_today_date_start": str(vn_now().date()),
                    "spend_today_date_stop": str(vn_now().date()),
                    "balance": 100000.0,
                    "threshold_amount": 500000.0,
                }
            ],
        },
        default_customer_id=cust.id,
    )
    acc = db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "9922000001").first()
    assert acc is not None
    assert acc.spend_today == 350000.0
    db.commit()

    today_vn = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    res = operational_dashboard(db, target_date=today_vn)
    assert Decimal(res["metrics"]["today_spend_by_currency"]["VND"]) >= Decimal("350000")
    row = next((r for r in res["top_accounts"] if r["act_id"] == "9922000001"), None)
    assert row is not None
    assert Decimal(row["spend"]) == Decimal("350000")
    assert Decimal(res["metrics"]["fee_by_currency"]["VND"]) >= Decimal("14000")

    acc.customer_id = None
    cust.is_active = False
    db.commit()


def test_batch_insights_resilient_when_one_account_raises_meta_400_and_refresh_returns_200(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app.connectors.meta import MetaAdsConnector, MetaAPIError
    from app.core.security import get_current_staff
    from app.db import get_db
    from app.main import app
    from app.models import StaffUser
    from app.models.via import SyncedAdAccount, ViaProfile

    via = ViaProfile(
        uid="via_resilient_01",
        profile_name="VIA Resilient",
        profile_dir="profiles/via_resilient_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(name="Cust Resilient", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.flush()

    a1 = SyncedAdAccount(via_profile_id=via.id, customer_id=cust.id, act_id="9933000001", name="TK OK 1", account_status=1, status_dot="LIVE", currency="VND")
    a2 = SyncedAdAccount(via_profile_id=via.id, customer_id=cust.id, act_id="9933000002", name="TK ERR 2", account_status=1, status_dot="LIVE", currency="VND")
    a3 = SyncedAdAccount(via_profile_id=via.id, customer_id=cust.id, act_id="9933000003", name="TK OK 3", account_status=1, status_dot="LIVE", currency="VND")
    db.add_all([a1, a2, a3])
    db.commit()

    conn = MetaAdsConnector(access_token="fake_tok", use_mock=False)

    def fake_graph_get_object(path, params=None):
        if path == "":
            raise MetaAPIError("Batch failed", status_code=400, error_code=100)
        if path == "act_9933000002":
            raise MetaAPIError("No permission", status_code=400, error_code=200)
        if path == "act_9933000001":
            return {"currency": "VND", "balance": "50000", "insights": _daily_insight("120000")}
        if path == "act_9933000003":
            return {"currency": "VND", "balance": "70000", "insights": _daily_insight("230000")}
        return {}

    monkeypatch.setattr(conn, "_graph_get_object", fake_graph_get_object)
    monkeypatch.setattr("app.services.meta_tokens.build_job_connector", lambda s: conn)

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        res = client.post("/api/v1/dashboard/refresh-live-spend")
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is False
        assert body["updated_count"] >= 2
        assert body["failed_count"] >= 1

        db.refresh(a1)
        db.refresh(a3)
        assert a1.spend_today == 120000.0
        assert a3.spend_today == 230000.0
        client.close()
    finally:
        app.dependency_overrides.clear()
        a1.customer_id = None
        a2.customer_id = None
        a3.customer_id = None
        cust.is_active = False
        db.commit()


def test_preferences_ui_auth_isolation_and_fx_owner_only(db):
    from fastapi.testclient import TestClient
    from app.core.security import get_current_staff
    from app.db import get_db
    from app.main import app
    from app.models import StaffUser

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        # 1. Không có auth -> 401/403
        unauth_res = client.put("/api/v1/preferences/ui", json={"customers_month": "2026-10"})
        assert unauth_res.status_code in (401, 403)

        # 2. 2 user khác nhau lưu customers_month không đè nhau
        user_a = StaffUser(id=101, username="staff_a", role="STAFF", is_active=True)
        user_b = StaffUser(id=102, username="staff_b", role="STAFF", is_active=True)

        app.dependency_overrides[get_current_staff] = lambda: user_a
        assert client.put("/api/v1/preferences/ui", json={"customers_month": "2026-11"}).status_code == 200
        # Staff thường gửi fx_rates -> bị từ chối 403
        assert client.put("/api/v1/preferences/ui", json={"fx_rates": {"USD": 99999}}).status_code == 403

        app.dependency_overrides[get_current_staff] = lambda: user_b
        assert client.put("/api/v1/preferences/ui", json={"customers_month": "2026-12"}).status_code == 200
        assert client.get("/api/v1/preferences/ui").json()["customers_month"] == "2026-12"

        app.dependency_overrides[get_current_staff] = lambda: user_a
        assert client.get("/api/v1/preferences/ui").json()["customers_month"] == "2026-11"
        client.close()
    finally:
        app.dependency_overrides.clear()
