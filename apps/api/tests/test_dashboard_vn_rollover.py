from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.connectors.meta import MetaAdsConnector
from app.models import AdAccount, Campaign, Customer, SpendSnapshot, SyncedAdAccount, ViaProfile
from app.models.spend import SOURCE_META_API, SOURCE_META_API_DATED, DATA_UNVERIFIED
from app.services.dashboard import operational_dashboard
from app.services.via_manager import sync_assigned_live_accounts_batch_insights, upsert_daily_account_snapshot

NOW = datetime(2026, 12, 2, 18, 21, tzinfo=timezone.utc)
DAY = date(2026, 12, 3)
OLD = datetime(2026, 12, 2, 16, 50, tzinfo=timezone.utc)


@pytest.fixture
def account(db):
    token = uuid4().hex
    via = ViaProfile(uid=token, profile_name="Fixture", profile_dir="fixture", user_agent="test", encrypted_credentials="")
    customer = Customer(name=token, is_active=True)
    db.add_all([via, customer]); db.flush()
    synced = SyncedAdAccount(act_id=str(uuid4().int)[:16], name="VN day fixture", via_profile_id=via.id,
        customer_id=customer.id, currency="VND", account_status=1, status_dot="LIVE", spend_today=11130241,
        last_report_synced_at=OLD, updated_at=OLD, threshold_amount=1)
    db.add(synced); db.commit()
    yield synced
    accounts = db.scalars(select(AdAccount).where(AdAccount.meta_ad_account_id.in_([synced.act_id, f"act_{synced.act_id}"]))).all()
    for ad in accounts:
        camps = db.scalars(select(Campaign).where(Campaign.ad_account_id == ad.id)).all()
        for camp in camps:
            db.query(SpendSnapshot).filter_by(campaign_id=camp.id).delete()
            db.delete(camp)
        db.flush(); db.delete(ad)
    db.delete(synced); db.delete(customer); db.delete(via); db.commit()


def total_for(data, account):
    return sum((Decimal(row["spend"]) for row in data["top_accounts"] if row["act_id"] == account.act_id), Decimal("0"))


def test_0121_vn_does_not_reuse_yesterday_cache(db, account):
    result = operational_dashboard(db, date_from=DAY, date_to=DAY, now=NOW)
    assert result["date_from"] == result["date_to"] == "2026-12-03"
    assert total_for(result, account) == 0
    assert account.spend_today == 11130241  # Do not erase history or zero stored data on rollover.
    assert account.act_id in result["unverified_today_accounts"]


@pytest.mark.parametrize("stamp", [OLD, NOW])
def test_timestamp_alone_cannot_verify_a_meta_day(db, account, stamp):
    account.last_report_synced_at = stamp; account.updated_at = stamp; db.commit()
    assert total_for(operational_dashboard(db, target_date=DAY, now=NOW), account) == 0


@pytest.mark.parametrize("start,stop", [("2026-12-02", "2026-12-02"), ("2026-12-03", "2026-12-04"), (None, None)])
def test_refresh_rejects_wrong_or_missing_response_period(db, account, start, stop):
    class Graph:
        def get_batch_account_insights(self, ids, **kwargs):
            assert kwargs["target_date"] == DAY
            return {account.act_id: {"spend_today": Decimal("11130241"),
                "spend_today_date_start": start, "spend_today_date_stop": stop}}
    result = sync_assigned_live_accounts_batch_insights(db, Graph(), now=NOW)
    assert result["failed_count"] == 1
    assert account.spend_today == 11130241 and account.last_report_synced_at == OLD
    assert not db.scalar(select(Campaign).where(Campaign.meta_campaign_id == f"daily_sync_{account.act_id}_{DAY}"))
    assert total_for(operational_dashboard(db, target_date=DAY, now=NOW), account) == 0


def test_refresh_corrects_polluted_day_with_zero_without_deleting_old_snapshot(db, account):
    ad = AdAccount(meta_ad_account_id=f"act_{account.act_id}", name="Fixture", timezone_name="UTC")
    db.add(ad); db.flush()
    camp = Campaign(meta_campaign_id=f"daily_sync_{account.act_id}_{DAY}", name="Legacy", ad_account_id=ad.id,
        customer_id=account.customer_id, recognition_status="CONFIRMED", report_period_start=DAY, report_period_end=DAY)
    db.add(camp); db.flush()
    old = SpendSnapshot(campaign_id=camp.id, snapshot_at=datetime(2026,12,3,16,55,tzinfo=timezone.utc),
        spend_amount=Decimal("11130241"), currency="VND", source=SOURCE_META_API, data_status="VERIFIED")
    db.add(old); db.commit()
    assert total_for(operational_dashboard(db, target_date=DAY, now=NOW), account) == 0
    class Graph:
        def get_batch_account_insights(self, ids, **kwargs):
            return {account.act_id: {"spend_today": Decimal("0"), "spend_today_date_start": str(DAY), "spend_today_date_stop": str(DAY)}}
    for _ in range(2):
        sync_assigned_live_accounts_batch_insights(db, Graph(), now=NOW)
    db.commit()
    rows = db.scalars(select(SpendSnapshot).where(SpendSnapshot.campaign_id == camp.id)).all()
    assert len(rows) == 2
    assert old.data_status == DATA_UNVERIFIED and old.spend_amount == Decimal("11130241")
    new = next(s for s in rows if s.source == SOURCE_META_API_DATED)
    assert new.snapshot_at == NOW and new.spend_amount == 0
    assert account.spend_today == 0 and account.last_report_synced_at == NOW
    result = operational_dashboard(db, target_date=DAY, now=NOW, force_refresh=True)
    assert total_for(result, account) == 0 and account.act_id not in result["unverified_today_accounts"]


def test_correct_period_is_counted_once_and_failed_refresh_preserves_it(db, account):
    class Graph:
        def get_batch_account_insights(self, ids, **kwargs):
            return {account.act_id: {"spend_today": Decimal("123"), "spend_today_date_start": str(DAY), "spend_today_date_stop": str(DAY)}}
    sync_assigned_live_accounts_batch_insights(db, Graph(), now=NOW)
    assert total_for(operational_dashboard(db, target_date=DAY, now=NOW), account) == 123
    class Failing:
        def get_batch_account_insights(self, ids, **kwargs):
            raise RuntimeError("fixture")
    sync_assigned_live_accounts_batch_insights(db, Failing(), now=NOW)
    assert total_for(operational_dashboard(db, target_date=DAY, now=NOW), account) == 123


def test_connector_uses_explicit_vn_ranges_and_preserves_meta_dates():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"act_123": {"currency": "VND", "insights": {"data": [
            {"spend": "11130241", "date_start": "2026-12-02", "date_stop": "2026-12-02"}]},
            "insights_yesterday": {"data": []}, "insights_month": {"data": []}}})
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(handler)) as graph:
        row = graph.get_batch_account_insights(["123"], target_date=DAY)["123"]
    fields = calls[0].url.params["fields"]
    assert 'time_range({"since":"2026-12-03","until":"2026-12-03"})' in fields
    assert "date_preset" not in fields and "date_start,date_stop" in fields
    assert row["spend_today_date_start"] == "2026-12-02"  # Not relabelled by the connector.


def test_refresh_http_endpoint_rejects_dec02_at_0121_vn_and_invalidates_cache(db, account, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.v1.dashboard import router
    from app.core.security import get_current_staff
    from app.db import get_db
    from app.models.app_setting import AppSetting
    from app.services.spend_reconciliation import _save_json_setting
    from app.services import via_manager
    real_now = via_manager.vn_now
    monkeypatch.setattr(via_manager, "vn_now", lambda value=None: real_now(value or NOW))
    class Graph:
        def get_batch_account_insights(self, ids, **kwargs):
            assert kwargs["target_date"] == DAY
            return {account.act_id: {"spend_today": Decimal("11130241"),
                "spend_today_date_start": "2026-12-02", "spend_today_date_stop": "2026-12-02"}}
    monkeypatch.setattr("app.services.meta_tokens.build_job_connector", lambda session: Graph())
    _save_json_setting(db, "dashboard_frozen:2026-12-03:2026-12-03", {"metrics": {"wrong": 11130241}})
    app = FastAPI(); app.include_router(router, prefix="/api/v1")
    app.dependency_overrides.update({get_db: lambda: db, get_current_staff: lambda: object()})
    response = TestClient(app).post("/api/v1/dashboard/refresh-live-spend")
    assert response.status_code == 200 and response.json()["ok"] is False
    assert account.last_report_synced_at == OLD
    assert not db.scalar(select(AppSetting).where(AppSetting.key.like("dashboard_frozen:%")))
    assert total_for(operational_dashboard(db, target_date=DAY, now=NOW, force_refresh=True), account) == 0


def test_historical_day_repair_does_not_replace_current_month_or_today_cache(db, account):
    upsert_daily_account_snapshot(db, account, DAY, Decimal("5000"), "monthly_sync", now=NOW)
    class Graph:
        def get_batch_account_insights(self, ids, **kwargs):
            day = kwargs["target_date"]
            return {account.act_id: {"spend_today": Decimal("10"), "spend_today_date_start": str(day), "spend_today_date_stop": str(day),
                "spend_this_month": Decimal("999"), "spend_this_month_date_start": "2026-12-01", "spend_this_month_date_stop": str(day)}}
    sync_assigned_live_accounts_batch_insights(db, Graph(), target_date=date(2026,12,2), now=NOW)
    monthly = db.scalar(select(Campaign).where(Campaign.meta_campaign_id == f"monthly_sync_{account.act_id}_2026-12"))
    snapshots = db.scalars(select(SpendSnapshot).where(SpendSnapshot.campaign_id == monthly.id)).all()
    assert len(snapshots) == 1 and snapshots[0].spend_amount == 5000
    assert monthly.report_period_end == DAY and account.spend_today == 11130241


def test_empty_insights_means_verified_zero_only_for_the_explicit_requested_range():
    with MetaAdsConnector(access_token="fixture", transport=httpx.MockTransport(lambda r: httpx.Response(200,
        json={"act_123": {"currency": "VND", "insights": {"data": []}}}))) as graph:
        row = graph.get_batch_account_insights(["123"], target_date=DAY)["123"]
    assert row["spend_today"] == 0
    assert row["spend_today_date_start"] == row["spend_today_date_stop"] == "2026-12-03"
