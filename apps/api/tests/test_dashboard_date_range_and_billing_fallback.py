"""Unit test cho operational_dashboard đa ngày (date_from -> date_to), spend_breakdown_accounts và fallback ngưỡng."""

from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
import pytest

pytestmark = pytest.mark.usefixtures("isolated_dashboard_customers")

from app.models.ad_account import AdAccount
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.spend import DATA_VERIFIED, SOURCE_META_API, SpendSnapshot
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.dashboard import operational_dashboard
from app.services.via_manager import encrypt_via_credentials, sync_assigned_live_accounts_batch_insights


def test_operational_dashboard_multi_day_range_and_breakdown(db):
    via = ViaProfile(
        uid="90001",
        profile_name="VIA Dashboard",
        profile_dir="profiles/90001",
        user_agent="Mozilla/5.0",
        encrypted_credentials=encrypt_via_credentials({"access_token": "tok_abc"}),
        uid_live_status="LIVE",
        token_status="ACTIVE",
    )
    cust = Customer(name="Khách Đa Ngày", telegram_chat_id="777001", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.flush()

    ad_acc = AdAccount(meta_ad_account_id="act_555666777", name="TKQC Test", timezone_name="Asia/Ho_Chi_Minh")
    synced = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="act_555666777",
        name="TKQC Test",
        status_dot="LIVE",
        account_status=1,
        currency="VND",
        balance=500000.0,
        threshold_amount=2000000.0,
    )
    db.add_all([ad_acc, synced])
    db.flush()

    # Hai ngày thuộc 2 tháng khác nhau: 2026-11-29 và 2026-12-01
    c1 = Campaign(
        meta_campaign_id="cmp_nov29",
        ad_account_id=ad_acc.id,
        customer_id=cust.id,
        name="Camp Nov 29",
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_end=date(2026, 11, 29),
    )
    c2 = Campaign(
        meta_campaign_id="cmp_dec01",
        ad_account_id=ad_acc.id,
        customer_id=cust.id,
        name="Camp Dec 01",
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_end=date(2026, 12, 1),
    )
    # Ngày ngoài khoảng chọn (2026-11-27) -> không được cộng vào tổng
    c_out = Campaign(
        meta_campaign_id="cmp_nov27",
        ad_account_id=ad_acc.id,
        customer_id=cust.id,
        name="Camp Out",
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_end=date(2026, 11, 27),
    )
    db.add_all([c1, c2, c_out])
    db.flush()

    db.add_all([
        SpendSnapshot(
            campaign_id=c1.id,
            snapshot_at=datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc),
            spend_amount=Decimal("1000000"),
            currency="VND",
            data_status=DATA_VERIFIED,
            source=SOURCE_META_API,
        ),
        SpendSnapshot(
            campaign_id=c2.id,
            snapshot_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
            spend_amount=Decimal("2500000"),
            currency="VND",
            data_status=DATA_VERIFIED,
            source=SOURCE_META_API,
        ),
        SpendSnapshot(
            campaign_id=c_out.id,
            snapshot_at=datetime(2026, 11, 27, 10, 0, tzinfo=timezone.utc),
            spend_amount=Decimal("9000000"),
            currency="VND",
            data_status=DATA_VERIFIED,
            source=SOURCE_META_API,
        ),
    ])
    db.commit()

    res = operational_dashboard(
        db,
        date_from=date(2026, 11, 28),
        date_to=date(2026, 12, 1),
        now=datetime(2026, 12, 2, 5, 0, tzinfo=timezone.utc),
    )

    assert res["date_from"] == "2026-11-28"
    assert res["date_to"] == "2026-12-01"
    assert Decimal(res["metrics"]["today_spend_by_currency"]["VND"]) == Decimal("3500000")
    assert Decimal(res["metrics"]["fee_by_currency"]["VND"]) == Decimal("140000.00")

    breakdown = res["spend_breakdown_accounts"]
    assert len(breakdown) == 1
    row = breakdown[0]
    assert row["customer_id"] == cust.id
    assert row["customer_name"] == "Khách Đa Ngày"
    assert row["meta_ad_account_id"] == "555666777"
    assert not row["meta_ad_account_id"].startswith("act_")
    assert row["spend_vnd"] == "3500000"
    assert row["service_fee_vnd"] == "140000"


def test_sync_assigned_live_accounts_fetches_missing_threshold_fallback(db):
    via = ViaProfile(
        uid="90002",
        profile_name="VIA Billing",
        profile_dir="profiles/90002",
        user_agent="Mozilla/5.0",
        encrypted_credentials=encrypt_via_credentials({"eaag_token": "EAAG_TEST_TOKEN"}),
        uid_live_status="LIVE",
        token_status="ACTIVE",
    )
    cust = Customer(name="Khách Ngưỡng", telegram_chat_id="777002", is_active=True)
    db.add_all([via, cust])
    db.flush()

    synced = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="act_888777666",
        name="TKQC Thiếu Ngưỡng",
        status_dot="LIVE",
        account_status=1,
        currency="VND",
        balance=300000.0,
        threshold=0.0,
        threshold_amount=0.0,
    )
    db.add(synced)
    db.commit()

    class FakeConnector:
        def get_batch_account_insights(self, act_ids, access_token=None, errors=None, target_date=None):
            return {
                "888777666": {
                    "spend_today": Decimal("120000"),
                    "spend_today_date_start": str(target_date), "spend_today_date_stop": str(target_date),
                    "spend_yesterday": None,
                    "spend_this_month": None,
                    "balance": Decimal("350000"),
                    "threshold_amount": None,
                }
            }

        def get_single_account_billing_cycle(self, act_id, access_token=None):
            assert act_id == "888777666"
            assert access_token == "EAAG_TEST_TOKEN"
            return {
                "threshold_amount": Decimal("4000000"),
                "is_prepay_account": False,
                "funding_source_summary": "VISA •••• 1234",
                "next_billing_date": "2026-12-10",
            }

    summary = sync_assigned_live_accounts_batch_insights(db, connector=FakeConnector())
    assert summary["updated"] == 1
    db.refresh(synced)
    assert synced.threshold_amount == 4000000.0
    assert synced.threshold == 4000000.0
    assert synced.funding_source_summary == "VISA •••• 1234"
    assert synced.next_bill_date == "2026-12-10"
    assert synced.is_prepay is False


def test_parse_flexible_sheet_date_variants():
    from app.services.customer_sheets import parse_flexible_sheet_date

    assert parse_flexible_sheet_date("2026-12-01") == "2026-12-01"
    assert parse_flexible_sheet_date("1/12", default_year=2026) == "2026-12-01"
    assert parse_flexible_sheet_date("01/12", default_year=2026) == "2026-12-01"
    assert parse_flexible_sheet_date("1/12/2026") == "2026-12-01"
    assert parse_flexible_sheet_date("01/12/2026") == "2026-12-01"
    assert parse_flexible_sheet_date("1-12", default_year=2026) == "2026-12-01"
    assert parse_flexible_sheet_date(46357) == "2026-12-01"
    assert parse_flexible_sheet_date("46357") == "2026-12-01"


def test_sync_assigned_accounts_includes_recently_die_account_spend(db):
    via = ViaProfile(
        uid="90003",
        profile_name="VIA Die Spend",
        profile_dir="profiles/90003",
        user_agent="Mozilla/5.0",
        encrypted_credentials=encrypt_via_credentials({"eaag_token": "EAAG_DIE_TEST"}),
        uid_live_status="LIVE",
        token_status="ACTIVE",
    )
    cust = Customer(name="Khách Có TK Mới DIE", telegram_chat_id="777003", is_active=True)
    db.add_all([via, cust])
    db.flush()

    die_acc = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="act_123123123",
        name="TKQC Vừa DIE Trong Ngày",
        status_dot="DIE",
        account_status=2,
        currency="VND",
        spend_today=0.0,
    )
    db.add(die_acc)
    db.commit()

    class FakeDieInsightsConnector:
        def get_batch_account_insights(self, act_ids, access_token=None, errors=None, target_date=None):
            assert "123123123" in act_ids
            return {
                "123123123": {
                    "spend_today": Decimal("750000"),
                    "spend_today_date_start": str(target_date), "spend_today_date_stop": str(target_date),
                    "spend_yesterday_date_start": str(target_date - timedelta(days=1)), "spend_yesterday_date_stop": str(target_date - timedelta(days=1)),
                    "spend_this_month_date_start": str(target_date.replace(day=1)), "spend_this_month_date_stop": str(target_date),
                    "spend_yesterday": Decimal("400000"),
                    "spend_this_month": Decimal("1150000"),
                    "balance": Decimal("200000"),
                    "threshold_amount": None,
                }
            }

    summary = sync_assigned_live_accounts_batch_insights(db, connector=FakeDieInsightsConnector())
    assert summary["updated"] == 1
    db.refresh(die_acc)
    assert die_acc.spend_today == 750000.0


def test_operational_dashboard_freezes_past_date_and_supports_force_refresh(db):
    via = ViaProfile(
        uid="90004",
        profile_name="VIA Freeze",
        profile_dir="profiles/90004",
        user_agent="Mozilla/5.0",
        encrypted_credentials=encrypt_via_credentials({"access_token": "tok_freeze"}),
        uid_live_status="LIVE",
        token_status="ACTIVE",
    )
    cust = Customer(name="Khách Freeze", telegram_chat_id="777004", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.flush()

    ad_acc = AdAccount(meta_ad_account_id="act_321321321", name="TK Freeze", timezone_name="Asia/Ho_Chi_Minh")
    synced = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="act_321321321",
        name="TK Freeze",
        status_dot="LIVE",
        account_status=1,
        currency="VND",
    )
    db.add_all([ad_acc, synced])
    db.flush()

    camp = Campaign(
        meta_campaign_id="cmp_freeze_1",
        ad_account_id=ad_acc.id,
        customer_id=cust.id,
        name="Camp Freeze 1",
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_end=date(2026, 11, 25),
    )
    db.add(camp)
    db.flush()

    snap = SpendSnapshot(
        campaign_id=camp.id,
        snapshot_at=datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc),
        spend_amount=Decimal("1000000"),
        currency="VND",
        data_status=DATA_VERIFIED,
        source=SOURCE_META_API,
    )
    db.add(snap)
    db.commit()

    vn_now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)

    # Lần 1: Tính toán và đóng băng ngày quá khứ 2026-11-25
    r1 = operational_dashboard(db, date_from=date(2026, 11, 25), date_to=date(2026, 11, 25), now=vn_now)
    assert r1["frozen_cache"] is False
    assert Decimal(r1["metrics"]["today_spend_by_currency"]["VND"]) == Decimal("1000000")

    # Thay đổi snapshot trong DB -> lần 2 phải trả về từ bản đóng băng (vẫn 1000000)
    snap.spend_amount = Decimal("2200000")
    db.commit()

    r2 = operational_dashboard(db, date_from=date(2026, 11, 25), date_to=date(2026, 11, 25), now=vn_now)
    assert r2["frozen_cache"] is True
    assert Decimal(r2["metrics"]["today_spend_by_currency"]["VND"]) == Decimal("1000000")

    # Lần 3 với force_refresh=True -> tính lại và cập nhật bản đóng băng (2200000)
    r3 = operational_dashboard(db, date_from=date(2026, 11, 25), date_to=date(2026, 11, 25), now=vn_now, force_refresh=True)
    assert r3["frozen_cache"] is False
    assert Decimal(r3["metrics"]["today_spend_by_currency"]["VND"]) == Decimal("2200000")

    # Lần 4 đọc lại -> bản đóng băng đã được cập nhật thành 2200000
    r4 = operational_dashboard(db, date_from=date(2026, 11, 25), date_to=date(2026, 11, 25), now=vn_now)
    assert r4["frozen_cache"] is True
    assert Decimal(r4["metrics"]["today_spend_by_currency"]["VND"]) == Decimal("2200000")
