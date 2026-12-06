from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import pytest

pytestmark = pytest.mark.usefixtures("isolated_dashboard_customers")
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.core.security import get_current_staff
from app.db import get_db
from app.main import app
from app.models import AdAccount, Campaign, SpendSnapshot, StaffUser
from app.models.campaign import RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.spend import DATA_VERIFIED, SOURCE_META_API
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.spend_reconciliation import (
    backup_customer_spend_to_internal_sheet,
    reconcile_customer_sheet_vs_meta,
)


def _seed_month_snapshot(db, customer_id: int, act_id: str, currency: str, amount: float | str, snap_date: date) -> None:
    from sqlalchemy import select
    ad_acc = db.scalar(select(AdAccount).where(AdAccount.meta_ad_account_id == f"act_{act_id}"))
    if ad_acc is None:
        ad_acc = AdAccount(
            meta_ad_account_id=f"act_{act_id}",
            name=f"TK {act_id}",
            timezone_name="Asia/Ho_Chi_Minh",
        )
        db.add(ad_acc)
        db.flush()
    camp = Campaign(
        meta_campaign_id=f"camp_{act_id}_{snap_date.isoformat()}",
        name=f"Camp {act_id} {snap_date.isoformat()}",
        ad_account_id=ad_acc.id,
        customer_id=customer_id,
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_start=snap_date,
        report_period_end=snap_date,
    )
    db.add(camp)
    db.flush()
    snap_at = datetime(snap_date.year, snap_date.month, snap_date.day, 12, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")).astimezone(timezone.utc)
    db.add(SpendSnapshot(
        campaign_id=camp.id,
        snapshot_at=snap_at,
        currency=currency,
        spend_amount=Decimal(str(amount)),
        source=SOURCE_META_API,
        data_status=DATA_VERIFIED,
    ))


def test_customer_spend_reconciliation_mismatch_and_internal_backup(db, monkeypatch):
    via = ViaProfile(
        uid="800111222",
        profile_name="VIA Recon Test",
        profile_dir="profiles/800111222",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    db.add(via)
    db.flush()

    cust = Customer(
        name="RECON_TEST_CUST",
        public_sheet_url="https://docs.google.com/spreadsheets/d/PUBLIC_CUST_SHEET_1234567890/edit#gid=111",
        internal_sheet_url="https://docs.google.com/spreadsheets/d/INTERNAL_ADMIN_SHEET_12345678/edit#gid=888",
        internal_sheet_tab_name="RECON_TEST_CUST T12",
        is_active=True,
    )
    db.add(cust)
    db.flush()

    acc = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="8800112233",
        name="TK Recon 1",
        status_dot="LIVE",
        currency="VND",
        amount_spent=11500000.0,
        total_spend=11500000.0,
    )
    db.add(acc)
    _seed_month_snapshot(db, cust.id, "8800112233", "VND", 11500000, date(2026, 12, 1))
    db.commit()

    def fake_direct_tab(customer, **kwargs):
        # Đảm bảo không bao giờ bị gọi để ghi; chỉ đọc public_sheet_url
        return {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "10000000"}},
                "c4_act_ids": ["8800112233"],
                "account_rows": [],
            }
        }

    monkeypatch.setattr("app.services.spend_reconciliation.read_customer_direct_sheet_tab", fake_direct_tab)

    recon = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-12", save_cache=True)
    db.commit()
    assert recon["discrepancy_status"] == "MISMATCH"
    assert recon["sheet_spend"] == "10000000"
    assert recon["meta_spend"] == "11500000"
    assert recon["spend_discrepancy"] == "1500000"
    assert recon["accounts"][0]["act_id"] == "8800112233"

    # Kiểm tra /api/v1/customers và /api/v1/reports/customers/{id}
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        list_res = client.get("/api/v1/customers")
        assert list_res.status_code == 200
        row = next(x for x in list_res.json() if x["id"] == cust.id)
        assert row["discrepancy_status"] == "MISMATCH"
        assert row["spend_discrepancy"] == "1500000"
        assert row["sheet_spend"] == "10000000"
        assert row["meta_spend"] == "11500000"

        rep_res = client.get(f"/api/v1/reports/customers/{cust.id}")
        assert rep_res.status_code == 200
        rep_recon = rep_res.json()["spend_reconciliation"]
        assert rep_recon["discrepancy_status"] == "MISMATCH"
        assert rep_recon["accounts"][0]["act_id"] == "8800112233"
        client.close()
    finally:
        app.dependency_overrides.clear()

    # Kiểm tra backup lên internal_sheet_url:
    # - K2 chứa công thức "=SUM(E4:E50)" -> phải được giữ nguyên 100%
    # - L2 không chứa công thức -> được phép ghi
    # - Tuyệt đối không ghi vào PUBLIC_CUST_SHEET_1234567890
    written_calls: list[dict] = []

    class FakeInternalBackupConn:
        def __init__(self, spreadsheet_id: str):
            assert spreadsheet_id == "INTERNAL_ADMIN_SHEET_12345678"
            assert spreadsheet_id != "PUBLIC_CUST_SHEET_1234567890"
            self.spreadsheet_id = spreadsheet_id

        def batch_get_values(self, ranges, value_render_option="FORMULA"):
            assert value_render_option == "FORMULA"
            return {ranges[0]: [["=SUM(E4:E50)", ""]]}

        def write_backup_cells(self, *, sheet_id, tab_title, cells_to_write, note_cell):
            written_calls.append({
                "spreadsheet_id": self.spreadsheet_id,
                "sheet_id": sheet_id,
                "tab_title": tab_title,
                "cells_to_write": cells_to_write,
                "note_cell": note_cell,
            })

    # 1. Dry-run preview
    dry_res = backup_customer_spend_to_internal_sheet(
        db,
        customer_ids=[cust.id],
        period="2026-12",
        dry_run=True,
        connector_factory=FakeInternalBackupConn,
    )
    assert len(written_calls) == 0
    dry_item = dry_res["results"][0]
    assert dry_item["preserved_formula_cells"] == ["'RECON_TEST_CUST T12'!K2"]
    assert [c["range"] for c in dry_item["cells_to_write"]] == ["'RECON_TEST_CUST T12'!L2"]
    assert "8800112233" in dry_item["cell_note"]
    assert "act_" not in dry_item["cell_note"]

    # 2. Ghi thật
    real_res = backup_customer_spend_to_internal_sheet(
        db,
        customer_ids=[cust.id],
        period="2026-12",
        dry_run=False,
        connector_factory=FakeInternalBackupConn,
    )
    db.commit()
    assert real_res["written_count"] == 1
    assert len(written_calls) == 1
    assert written_calls[0]["spreadsheet_id"] == "INTERNAL_ADMIN_SHEET_12345678"
    assert written_calls[0]["sheet_id"] == 888
    assert [c["range"] for c in written_calls[0]["cells_to_write"]] == ["'RECON_TEST_CUST T12'!L2"]
    assert "8800112233" in written_calls[0]["note_cell"]["note"]
    assert "act_" not in written_calls[0]["note_cell"]["note"]

    # 3. Chạy lại lần 2 với số liệu không đổi -> phải skip an toàn (chống spam API)
    second_res = backup_customer_spend_to_internal_sheet(
        db,
        customer_ids=[cust.id],
        period="2026-12",
        dry_run=False,
        connector_factory=FakeInternalBackupConn,
    )
    assert second_res["skipped_unchanged"] == 1
    assert second_res["written_count"] == 0
    assert len(written_calls) == 1


def test_reconcile_14_vs_13_missing_on_sheet(db, monkeypatch):
    via = ViaProfile(
        uid="800222333",
        profile_name="VIA 14v13",
        profile_dir="profiles/800222333",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    db.add(via)
    db.flush()

    cust = Customer(
        name="CUST_14_VS_13",
        public_sheet_url="https://docs.google.com/spreadsheets/d/SHEET_14V13_1234567890/edit#gid=10",
        is_active=True,
    )
    db.add(cust)
    db.flush()

    # 14 TKQC Meta: 13 cái đầu tổng 40tr, cái thứ 14 là 10tr -> tổng 50tr
    for idx in range(1, 14):
        amt = 10000000.0 if idx == 1 else 2500000.0
        act_id = f"91000000{idx:02d}"
        db.add(SyncedAdAccount(
            via_profile_id=via.id,
            customer_id=cust.id,
            act_id=act_id,
            name=f"TK {idx}",
            status_dot="LIVE",
            currency="VND",
            amount_spent=amt,
            total_spend=amt,
        ))
        _seed_month_snapshot(db, cust.id, act_id, "VND", amt, date(2026, 11, 15))
    db.add(SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="9100000014",
        name="TK Missing",
        status_dot="LIVE",
        currency="VND",
        amount_spent=10000000.0,
        total_spend=10000000.0,
    ))
    _seed_month_snapshot(db, cust.id, "9100000014", "VND", 10000000.0, date(2026, 11, 15))
    db.commit()

    account_rows = [
        {"account_id": f"91000000{idx:02d}", "spend_vnd": "10000000" if idx == 1 else "2500000"}
        for idx in range(1, 14)
    ]
    monkeypatch.setattr(
        "app.services.spend_reconciliation.read_customer_direct_sheet_tab",
        lambda c, **kw: {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "40000000"}},
                "c4_act_ids": [f"91000000{idx:02d}" for idx in range(1, 14)],
                "account_rows": account_rows,
            }
        },
    )

    recon = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-11", save_cache=True)
    db.commit()
    assert recon["crm_account_count"] == 14
    assert recon["sheet_account_count"] == 13
    assert recon["mismatched_accounts_count"] == 1
    assert recon["discrepancy_status"] == "MISMATCH"
    missing_row = next(a for a in recon["accounts"] if a["act_id"] == "9100000014")
    assert missing_row["reason"] == "MISSING_ON_SHEET"
    assert missing_row["diff"] == "10000000"


def test_reconcile_non_canceling_plus_10m_and_minus_10m_and_month_cache(db, monkeypatch):
    via = ViaProfile(
        uid="800333444",
        profile_name="VIA Cancel Test",
        profile_dir="profiles/800333444",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    db.add(via)
    db.flush()

    cust = Customer(
        name="CUST_NON_CANCEL",
        public_sheet_url="https://docs.google.com/spreadsheets/d/SHEET_CANCEL_1234567890/edit#gid=20",
        is_active=True,
    )
    db.add(cust)
    db.flush()

    # TKQC A: Meta 60tr, Sheet 50tr (+10tr)
    # TKQC B: Meta 60tr, Sheet 70tr (-10tr)
    # Tổng Meta 120tr == Tổng Sheet 120tr nhưng vẫn phải bắt MISMATCH 2 TKQC!
    db.add_all([
        SyncedAdAccount(
            via_profile_id=via.id, customer_id=cust.id, act_id="9200000001",
            name="TK A", status_dot="LIVE", currency="VND", amount_spent=60000000.0, total_spend=60000000.0,
        ),
        SyncedAdAccount(
            via_profile_id=via.id, customer_id=cust.id, act_id="9200000002",
            name="TK B", status_dot="LIVE", currency="VND", amount_spent=60000000.0, total_spend=60000000.0,
        ),
    ])
    _seed_month_snapshot(db, cust.id, "9200000001", "VND", 60000000.0, date(2026, 11, 20))
    _seed_month_snapshot(db, cust.id, "9200000002", "VND", 60000000.0, date(2026, 11, 20))
    _seed_month_snapshot(db, cust.id, "9200000001", "VND", 60000000.0, date(2026, 12, 1))
    _seed_month_snapshot(db, cust.id, "9200000002", "VND", 60000000.0, date(2026, 12, 1))
    db.commit()

    def fake_tab(c, period=None, **kw):
        if period == "2026-11":
            return {
                "tab": {
                    "tab_source_totals": {"spend_vnd": {"value": "120000000"}},
                    "c4_act_ids": ["9200000001", "9200000002"],
                    "account_rows": [
                        {"account_id": "9200000001", "spend_vnd": "50000000"},
                        {"account_id": "9200000002", "spend_vnd": "70000000"},
                    ],
                }
            }
        return {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "120000000"}},
                "c4_act_ids": ["9200000001", "9200000002"],
                "account_rows": [
                    {"account_id": "9200000001", "spend_vnd": "60000000"},
                    {"account_id": "9200000002", "spend_vnd": "60000000"},
                ],
            }
        }

    monkeypatch.setattr("app.services.spend_reconciliation.read_customer_direct_sheet_tab", fake_tab)

    recon_nov = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-11", save_cache=True)
    recon_dec = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-12", save_cache=True)
    db.commit()

    assert recon_nov["discrepancy_status"] == "MISMATCH"
    assert recon_nov["mismatched_accounts_count"] == 2
    assert recon_nov["abs_discrepancy"] == "20000000"
    by_act = {a["act_id"]: a for a in recon_nov["accounts"]}
    assert by_act["9200000001"]["reason"] == "SHEET_UNDER"
    assert by_act["9200000001"]["diff"] == "10000000"
    assert by_act["9200000002"]["reason"] == "SHEET_OVER"
    assert by_act["9200000002"]["diff"] == "-10000000"

    assert recon_dec["discrepancy_status"] == "MATCHED"
    assert recon_dec["mismatched_accounts_count"] == 0

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        res_nov = client.get("/api/v1/customers?month=2026-11")
        assert res_nov.status_code == 200
        row_nov = next(x for x in res_nov.json() if x["id"] == cust.id)
        assert row_nov["discrepancy_month"] == "2026-11"
        assert row_nov["discrepancy_status"] == "MISMATCH"
        assert row_nov["mismatched_accounts_count"] == 2

        res_dec = client.get("/api/v1/customers?month=2026-12")
        assert res_dec.status_code == 200
        row_dec = next(x for x in res_dec.json() if x["id"] == cust.id)
        assert row_dec["discrepancy_month"] == "2026-12"
        assert row_dec["discrepancy_status"] == "MATCHED"
        client.close()
    finally:
        app.dependency_overrides.clear()


def test_fx_conversion_and_no_act_prefix_in_reconciliation(db, monkeypatch):
    from decimal import Decimal
    from app.models.via import SyncedAdAccount, ViaProfile

    via = ViaProfile(
        uid="via_fx_01",
        profile_name="VIA FX",
        profile_dir="profiles/via_fx_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(
        name="Cust FX",
        fee_rate=Decimal("0.04"),
        is_active=True,
        public_sheet_url="https://docs.google.com/spreadsheets/d/fx_sheet/edit#gid=0",
    )
    db.add_all([via, cust])
    db.flush()

    db.add_all([
        SyncedAdAccount(
            via_profile_id=via.id, customer_id=cust.id, act_id="9400000001",
            name="TK USD", status_dot="LIVE", currency="USD", amount_spent=100.0, total_spend=100.0,
        ),
        SyncedAdAccount(
            via_profile_id=via.id, customer_id=cust.id, act_id="9400000002",
            name="TK GBP", status_dot="LIVE", currency="GBP", amount_spent=10.0, total_spend=10.0,
        ),
    ])
    _seed_month_snapshot(db, cust.id, "9400000001", "USD", 100.0, date(2026, 12, 1))
    _seed_month_snapshot(db, cust.id, "9400000002", "GBP", 10.0, date(2026, 12, 1))
    db.commit()

    def fake_tab(c, period=None, **kw):
        return {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "2545000"}},
                "c4_act_ids": ["9400000001", "9400000002"],
                "account_rows": [
                    {"account_id": "9400000001", "spend_vnd": "2545000"},
                    {"account_id": "9400000002", "spend_vnd": "300000"},
                ],
            }
        }

    monkeypatch.setattr("app.services.spend_reconciliation.read_customer_direct_sheet_tab", fake_tab)

    recon = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-12", save_cache=False)
    # 100 USD * 25450 + 10 GBP * 32100 = 2545000 + 321000 = 2866000 VND
    assert recon["meta_spend_vnd"] == "2866000"
    assert recon["abs_discrepancy_vnd"] == "21000"
    assert recon["discrepancy_status"] == "MISMATCH"
    assert "act_" not in (recon.get("discrepancy_summary") or "")
    assert "000002" in (recon.get("discrepancy_summary") or "")


def test_lifetime_amount_spent_from_november_not_leaked_to_december(db, monkeypatch):
    via = ViaProfile(
        uid="via_nov_leak_01",
        profile_name="VIA Nov Leak",
        profile_dir="profiles/via_nov_leak_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(
        name="Cust No Leak",
        fee_rate=Decimal("0.04"),
        is_active=True,
        public_sheet_url="https://docs.google.com/spreadsheets/d/noleak/edit#gid=0",
    )
    db.add_all([via, cust])
    db.flush()
    db.add(SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="9500000001",
        name="TK T11",
        status_dot="LIVE",
        currency="VND",
        amount_spent=50000000.0,
        total_spend=50000000.0,
        spend_today=0.0,
    ))
    _seed_month_snapshot(db, cust.id, "9500000001", "VND", 50000000.0, date(2026, 11, 25))
    db.commit()

    monkeypatch.setattr(
        "app.services.spend_reconciliation.read_customer_direct_sheet_tab",
        lambda c, period=None, **kw: {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "50000000" if period == "2026-11" else "0"}},
                "c4_act_ids": ["9500000001"],
                "account_rows": [{"account_id": "9500000001", "spend_vnd": "50000000" if period == "2026-11" else "0"}],
            }
        },
    )

    recon_nov = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-11", save_cache=False)
    recon_dec = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-12", save_cache=False)
    assert recon_nov["meta_spend_vnd"] == "50000000"
    assert recon_dec["meta_spend_vnd"] == "0"
    assert recon_dec["discrepancy_status"] == "MATCHED"


def test_monthly_fx_and_fee_isolation_between_months(db, monkeypatch):
    via = ViaProfile(
        uid="via_month_iso_01",
        profile_name="VIA Month Iso",
        profile_dir="profiles/via_month_iso_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(
        name="Cust Month Iso",
        fee_rate=Decimal("0.04"),
        is_active=True,
        public_sheet_url="https://docs.google.com/spreadsheets/d/month_iso/edit#gid=0",
    )
    db.add_all([via, cust])
    db.flush()
    db.add(SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="9600000001",
        name="TK USD Iso",
        status_dot="LIVE",
        currency="USD",
        amount_spent=200.0,
        total_spend=200.0,
    ))
    _seed_month_snapshot(db, cust.id, "9600000001", "USD", 100.0, date(2026, 11, 20))
    _seed_month_snapshot(db, cust.id, "9600000001", "USD", 100.0, date(2026, 12, 1))
    db.commit()

    monkeypatch.setattr(
        "app.services.spend_reconciliation.read_customer_direct_sheet_tab",
        lambda c, period=None, **kw: {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "2545000"}},
                "c4_act_ids": ["9600000001"],
                "account_rows": [{"account_id": "9600000001", "spend_vnd": "2545000"}],
            }
        },
    )

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        assert client.put("/api/v1/preferences/monthly-rates", json={"month": "2026-12", "fx_rates": {"USD": 26000}}).status_code == 200
        assert client.put(f"/api/v1/customers/{cust.id}/monthly-fee", json={"month": "2026-12", "fee_rate": 0.06}).status_code == 200

        recon_nov = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-11", save_cache=False)
        recon_dec = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-12", save_cache=False)
        assert recon_nov["meta_spend_vnd"] == "2545000"
        assert recon_nov["fee_rate"] == "0.04"
        assert recon_dec["meta_spend_vnd"] == "2600000"
        assert recon_dec["fee_rate"] == "0.06"
        client.close()
    finally:
        app.dependency_overrides.clear()


def test_bridge_sync_yesterday_snapshot_shows_on_dashboard_date(db):
    from datetime import timedelta
    from app.services.via_manager import ingest_extension_payload

    via = ViaProfile(
        uid="via_bridge_yday",
        profile_name="VIA Bridge Yday",
        profile_dir="profiles/via_bridge_yday",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(name="Cust Bridge Yday", fee_rate=Decimal("0.04"), is_active=True)
    db.add_all([via, cust])
    db.commit()

    res = ingest_extension_payload(
        db,
        {
            "uid": "via_bridge_yday",
            "ad_accounts": [
                {
                    "act_id": "9700000001",
                    "name": "TK Bridge Yday",
                    "account_status": 1,
                    "currency": "USD",
                    "amount_spent": 75.0,
                    "spend_today": 25.0,
                    "spend_today_date_start": str(datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()),
                    "spend_today_date_stop": str(datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()),
                    "spend_yesterday": 50.0,
                    "spend_yesterday_date_start": str(datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date() - timedelta(days=1)),
                    "spend_yesterday_date_stop": str(datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date() - timedelta(days=1)),
                }
            ],
        },
        default_customer_id=cust.id,
    )
    assert res.get("success") is True
    acc = db.query(SyncedAdAccount).filter(SyncedAdAccount.act_id == "9700000001").first()
    assert acc is not None
    acc.customer_id = cust.id
    db.commit()

    yesterday_iso = (datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date() - timedelta(days=1)).isoformat()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        dash = client.get(f"/api/v1/dashboard/operational?date={yesterday_iso}")
        assert dash.status_code == 200
        body = dash.json()
        assert body["selected_date"] == yesterday_iso
        row_97 = next((r for r in body["top_accounts"] if r["act_id"] == "9700000001"), None)
        assert row_97 is not None
        assert Decimal(row_97["spend"]) == Decimal("50.00")
        client.close()
    finally:
        app.dependency_overrides.clear()


def test_bulk_monthly_fee_update_isolated_from_other_months(db):
    c1 = Customer(name="Bulk Fee 1", fee_rate=Decimal("0.04"), is_active=True)
    c2 = Customer(name="Bulk Fee 2", fee_rate=Decimal("0.04"), is_active=True)
    c3 = Customer(name="Bulk Fee 3", fee_rate=Decimal("0.05"), is_active=True)
    db.add_all([c1, c2, c3])
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        res = client.put(
            "/api/v1/customers/monthly-fee/bulk",
            json={
                "customer_ids": [c1.id, c2.id, c3.id],
                "month": "2026-12",
                "fee_rate": 0.07,
                "also_update_default": False,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["updated_count"] == 3

        nov_list = client.get("/api/v1/customers?month=2026-11").json()
        dec_list = client.get("/api/v1/customers?month=2026-12").json()
        nov_by_id = {x["id"]: x for x in nov_list}
        dec_by_id = {x["id"]: x for x in dec_list}

        assert nov_by_id[c1.id]["monthly_fee_rate"] == "0.04"
        assert nov_by_id[c3.id]["monthly_fee_rate"] == "0.05"
        assert Decimal(dec_by_id[c1.id]["monthly_fee_rate"]) == Decimal("0.07")
        assert Decimal(dec_by_id[c2.id]["monthly_fee_rate"]) == Decimal("0.07")
        assert Decimal(dec_by_id[c3.id]["monthly_fee_rate"]) == Decimal("0.07")
        client.close()
    finally:
        app.dependency_overrides.clear()


def test_unknown_foreign_currency_not_multiplied_by_one(db, monkeypatch):
    via = ViaProfile(
        uid="via_unknown_fx_01",
        profile_name="VIA Unknown FX",
        profile_dir="profiles/via_unknown_fx_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(
        name="Cust Unknown FX",
        fee_rate=Decimal("0.04"),
        is_active=True,
        public_sheet_url="https://docs.google.com/spreadsheets/d/unknown_fx/edit#gid=0",
    )
    db.add_all([via, cust])
    db.flush()

    db.add(SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="9944000001",
        name="TK Exotic Currency",
        status_dot="LIVE",
        currency="ZZZ",
        amount_spent=500.0,
        total_spend=500.0,
    ))
    _seed_month_snapshot(db, cust.id, "9944000001", "ZZZ", 500.0, date(2026, 12, 1))
    db.commit()

    monkeypatch.setattr(
        "app.services.spend_reconciliation.read_customer_direct_sheet_tab",
        lambda c, period=None, **kw: {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "0"}},
                "c4_act_ids": ["9944000001"],
                "account_rows": [{"account_id": "9944000001", "spend_vnd": "0"}],
            }
        },
    )

    recon = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-12", save_cache=False)
    assert recon["meta_spend_vnd"] == "0"
    assert recon["missing_fx_currencies"] == ["ZZZ"]
    cust.is_active = False
    db.commit()


def test_inactive_die_accounts_from_prev_month_not_flagged_missing_on_sheet(db, monkeypatch):
    via = ViaProfile(
        uid="via_die_inactive_01",
        profile_name="VIA Die Inactive",
        profile_dir="profiles/via_die_inactive_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(
        name="Cust 4 DIE T11",
        fee_rate=Decimal("0.04"),
        is_active=True,
        public_sheet_url="https://docs.google.com/spreadsheets/d/die_t11/edit#gid=0",
    )
    db.add_all([via, cust])
    db.flush()

    for idx in range(1, 5):
        act_id = f"98000000{idx:02d}"
        db.add(SyncedAdAccount(
            via_profile_id=via.id,
            customer_id=cust.id,
            act_id=act_id,
            name=f"TK DIE {idx}",
            account_status=2,
            status_dot="DIE",
            currency="VND",
            amount_spent=10000000.0,
            total_spend=10000000.0,
            spend_today=0.0,
        ))
        _seed_month_snapshot(db, cust.id, act_id, "VND", 10000000.0, date(2026, 11, 15))
    db.commit()

    monkeypatch.setattr(
        "app.services.spend_reconciliation.read_customer_direct_sheet_tab",
        lambda c, period=None, **kw: {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "0"}},
                "c4_act_ids": [],
                "account_rows": [],
            }
        },
    )

    recon_dec = reconcile_customer_sheet_vs_meta(db, cust.id, period="2026-12", save_cache=False)
    assert recon_dec["discrepancy_status"] == "MATCHED"
    assert recon_dec["mismatched_accounts_count"] == 0
    assert recon_dec["crm_account_count"] == 0
    assert all(a["reason"] == "INACTIVE_IN_MONTH" for a in recon_dec["accounts"])


def test_batch_insights_sync_today_yesterday_this_month_and_reconcile(db, monkeypatch):
    from datetime import timedelta
    from app.services.via_manager import sync_assigned_live_accounts_batch_insights

    via = ViaProfile(
        uid="via_batch_ins_01",
        profile_name="VIA Batch Ins",
        profile_dir="profiles/via_batch_ins_01",
        user_agent="Mozilla/5.0",
        encrypted_credentials="",
    )
    cust = Customer(
        name="Cust Batch Ins",
        fee_rate=Decimal("0.04"),
        is_active=True,
        public_sheet_url="https://docs.google.com/spreadsheets/d/batch_ins/edit#gid=0",
    )
    db.add_all([via, cust])
    db.flush()
    acc = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=cust.id,
        act_id="9900000001",
        name="TK Batch Ins",
        account_status=1,
        status_dot="LIVE",
        currency="VND",
        balance=200000.0,
        threshold_amount=1000000.0,
    )
    db.add(acc)
    db.commit()

    class FakeBatchConn:
        def get_batch_account_insights(self, act_ids, target_date=None, **kwargs):
            assert "9900000001" in act_ids
            return {
                "9900000001": {
                    "spend_today": Decimal("500000"),
                    "spend_today_date_start": str(target_date), "spend_today_date_stop": str(target_date),
                    "spend_yesterday_date_start": str(target_date - timedelta(days=1)), "spend_yesterday_date_stop": str(target_date - timedelta(days=1)),
                    "spend_this_month_date_start": str(target_date.replace(day=1)), "spend_this_month_date_stop": str(target_date),
                    "spend_yesterday": Decimal("300000"),
                    "spend_this_month": Decimal("800000"),
                }
            }

    res = sync_assigned_live_accounts_batch_insights(db, connector=FakeBatchConn())
    db.commit()
    assert res["updated"] >= 1

    vn_today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()
    vn_yesterday = vn_today - timedelta(days=1)
    cur_month = vn_today.strftime("%Y-%m")

    monkeypatch.setattr(
        "app.services.spend_reconciliation.read_customer_direct_sheet_tab",
        lambda c, period=None, **kw: {
            "tab": {
                "tab_source_totals": {"spend_vnd": {"value": "800000"}},
                "c4_act_ids": ["9900000001"],
                "account_rows": [{"account_id": "9900000001", "spend_vnd": "800000"}],
            }
        },
    )
    recon = reconcile_customer_sheet_vs_meta(db, cust.id, period=cur_month, save_cache=False)
    assert recon["meta_spend_vnd"] == "800000"
    assert recon["discrepancy_status"] == "MATCHED"

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(id=1, username="test_owner", role="OWNER", is_active=True)
    try:
        client = TestClient(app)
        d_today = client.get(f"/api/v1/dashboard/operational?date={vn_today.isoformat()}").json()
        r_today = next((r for r in d_today["top_accounts"] if r["act_id"] == "9900000001"), None)
        assert r_today is not None
        assert Decimal(r_today["spend"]) == Decimal("500000")

        d_yday = client.get(f"/api/v1/dashboard/operational?date={vn_yesterday.isoformat()}").json()
        r_yday = next((r for r in d_yday["top_accounts"] if r["act_id"] == "9900000001"), None)
        assert r_yday is not None
        assert Decimal(r_yday["spend"]) == Decimal("300000")
        client.close()
    finally:
        app.dependency_overrides.clear()
        acc.customer_id = None
        cust.is_active = False
        db.commit()


def test_reconcile_month_reports_sheet_read_problems_instead_of_swallowing(db, monkeypatch):
    """`/customers/reconcile-month` phải trả lý do từng khách không đọc được chi tiêu báo cáo."""
    # Khách có link Sheet nhưng đọc tab tháng bị lỗi (thiếu tab/sai quyền SA) — không được nuốt lỗi.
    cust_err = Customer(
        name="RECON_PROBLEM_SHEET_ERR",
        public_sheet_url="https://docs.google.com/spreadsheets/d/PROBLEM_SHEET_1234567890/edit#gid=0",
        is_active=True,
    )
    # Khách KHÔNG có link Sheet và TKQC = 0 — vẫn phải được đối soát và nêu rõ thiếu link.
    cust_nolink = Customer(name="RECON_PROBLEM_NO_LINK", is_active=True)
    db.add_all([cust_err, cust_nolink])
    db.commit()

    def raising_direct_tab(customer, **kwargs):
        raise RuntimeError("Service Account không có quyền mở Google Sheet")

    monkeypatch.setattr(
        "app.services.spend_reconciliation.read_customer_direct_sheet_tab", raising_direct_tab
    )

    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_staff] = lambda: StaffUser(
        id=1, username="test_owner", role="OWNER", is_active=True
    )
    try:
        client = TestClient(app)
        res = client.post("/api/v1/customers/reconcile-month", json={"month": "2026-12"})
        assert res.status_code == 200
        body = res.json()
        assert body["month"] == "2026-12"
        problems = {p["customer_id"]: p for p in body["problems"]}

        # Khách lỗi đọc Sheet: nêu rõ lỗi thực tế, không giữ 0 đ im lặng.
        assert cust_err.id in problems
        assert "Service Account" in problems[cust_err.id]["reason"]
        assert problems[cust_err.id]["status"] == "NO_DATA"

        # Khách chưa gắn link Sheet: lý do rõ ràng, vẫn được đối soát (không bị lọc bỏ).
        assert cust_nolink.id in problems
        assert "Chưa gắn link Sheet" in problems[cust_nolink.id]["reason"]

        # Lỗi đọc Sheet được lưu cache và lộ ra GET /customers để trang hiển thị lý do.
        list_res = client.get("/api/v1/customers?month=2026-12")
        assert list_res.status_code == 200
        err_row = next(x for x in list_res.json() if x["id"] == cust_err.id)
        assert err_row["discrepancy_status"] == "NO_DATA"
        assert "Service Account" in (err_row["sheet_error"] or "")
        client.close()
    finally:
        app.dependency_overrides.clear()
        cust_err.is_active = False
        cust_nolink.is_active = False
        db.commit()

