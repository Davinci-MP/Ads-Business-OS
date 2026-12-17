"""D-118: /analytics đọc 3 nguồn (Sheets đối soát, SMIT/DB, Kho nguyên liệu), Meta không kết nối vẫn có số."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.analytics import router as analytics_router
from app.api.v1.materials import router as materials_router
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.models.sheet_reports import SheetReportSnapshot, SheetReportSource
from app.models.staff import StaffUser
from app.models.via import SyncedAdAccount, ViaProfile
from app.services import analytics as svc
from app.services.analytics import _months


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "analytics-fixture-signing-key")
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())
    monkeypatch.setattr(svc, "window", lambda days, today=None: (date(2026, 12, 1), date(2026, 12, 17)))
    admin = StaffUser(username="an-admin", role="ADMIN", password_hash="fixture", is_active=True)
    staff = StaffUser(username="an-staff", role="STAFF_OPS", password_hash="fixture", is_active=True, permissions=["can_manage_materials"])
    db.add_all([admin, staff])
    db.commit()
    app = FastAPI()
    app.include_router(analytics_router, prefix="/api/v1")
    app.include_router(materials_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    return SimpleNamespace(db=db, admin=admin, staff=staff, client=TestClient(app),
                           auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def get(ctx, user=None, **params):
    q = {"days": 30, "currency": "VND", **params}
    return ctx.client.get("/api/v1/analytics/overview", params=q, headers=ctx.auth(user or ctx.admin))


def seed_sheet(db):
    src = SheetReportSource(period="2026-12", spreadsheet_id="s1", name="T12", mapping_version="v1", mapping_config={}, active=True)
    db.add(src)
    db.flush()
    tabs = [
        {"display_name": "VIKTOR", "daily": [
            {"business_date": "2026-12-01", "spend_by_currency": {"USD": "10.10"}, "spend_vnd": "270000.50", "fee_by_currency": {"VND": "10800.02"}},
            {"business_date": "2026-12-02", "spend_by_currency": {"VND": "100000"}, "spend_vnd": "100000", "fee_by_currency": {}},
            {"business_date": "2026-11-30", "spend_by_currency": {"VND": "999"}, "spend_vnd": "999", "fee_by_currency": {}},
        ]},
        {"display_name": "ANNA", "daily": [{"business_date": "2026-12-01", "spend_by_currency": {"USD": "5.005"}, "spend_vnd": None, "fee_by_currency": {"USD": "0.2"}}]},
    ]
    db.add(SheetReportSnapshot(source_id=src.id, read_at=date_dt(), mapping_version="v1", mapping_config={}, quality="OK", report={"customers": tabs}))
    db.commit()


def date_dt():
    from datetime import datetime, timezone
    return datetime(2026, 12, 17, tzinfo=timezone.utc)


def seed_smit(db):
    p = ViaProfile(uid="1", profile_name="p", profile_dir="/tmp/p1", user_agent="ua", encrypted_credentials="x")
    db.add(p)
    db.flush()
    rows = [
        ("act_1", "LIVE", "NONE", "VND", 1000000.1, "bm1", "BM Một"),
        ("act_2", "LIVE", "NONE", "VND", 500000.2, "bm1", "BM Một"),
        ("act_3", "DIE", "POLICY", "VND", 300000, None, None),
        ("act_4", "WARNING", "NONE", "USD", 77.7, "bm2", "BM Hai"),
    ]
    for act, st, reason, cur, spend, bm, bmn in rows:
        db.add(SyncedAdAccount(via_profile_id=p.id, act_id=act, name=act, status_dot=st, disable_reason=reason,
                               currency=cur, total_spend=spend, owner_bm_id=bm, owner_bm_name=bmn))
    db.commit()


def test_months_spans_year_boundary():
    assert _months(date(2026, 11, 20), date(2027, 1, 3)) == ["2026-11", "2026-12", "2027-01"]


def test_all_three_sources_with_meta_disconnected(ctx):
    seed_sheet(ctx.db)
    seed_smit(ctx.db)
    assert ctx.client.post("/api/v1/materials/sales", headers=ctx.auth(ctx.admin), json={
        "sale_date": "2026-12-05", "item_type": "VIA", "quantity": 2, "unit_price_usd": "5", "buyer_name": "Lẻ"}).status_code in (200, 201)
    assert ctx.client.post("/api/v1/materials/purchases", headers=ctx.auth(ctx.admin), json={
        "purchase_date": "2026-12-04", "item_category": "VIA", "unit_price_vnd": "50000", "quantity": 2}).status_code == 201
    body = get(ctx).json()
    spend = body["spend"]
    assert spend["preferred"] == "sheets" and spend["meta"] is None
    sheets = spend["sheets"]
    assert sheets["source"] == "Sheets đối soát" and sheets["has_data"]
    # VND: ngày 1 dùng spend_vnd (270000.50), ngày 2 = 100000; ngày 11-30 ngoài cửa sổ; ANNA không có VND → bỏ qua
    assert [(r["business_date"], r["spend"], r["fee"]) for r in sheets["trend"]] == [
        ("2026-12-01", "270000.50", "10800.02"), ("2026-12-02", "100000.00", "0.00")]
    assert sheets["total_spend"] == "370000.50"
    assert [c["name"] for c in sheets["by_customer"]] == ["VIKTOR"]
    assert set(sheets["available_currencies"]) == {"USD", "VND"}
    smit = body["smit"]
    assert smit["source"] == "SMIT / DB"
    assert smit["status_counts"] == {"LIVE": 2, "WARNING": 1, "DIE": 1, "OTHER": 0}
    assert smit["bm_spend"][0] == {"bm_id": "bm1", "name": "BM Một", "spend": "1500000.30", "accounts": 2}
    assert smit["bm_spend"][1] == {"bm_id": None, "name": "Chưa gắn BM", "spend": "300000.00", "accounts": 1}
    assert smit["disable_reasons"] == [{"reason": "POLICY", "count": 1}]
    mat = body["materials"]
    assert mat["source"] == "Kho nguyên liệu"
    assert (mat["total_revenue_usd"], mat["total_purchase_vnd"]) == ("10.00", "100000")


def test_currency_filter_never_mixes_usd_and_vnd(ctx):
    seed_sheet(ctx.db)
    seed_smit(ctx.db)
    usd = get(ctx, currency="usd").json()
    assert usd["currency"] == "USD"
    sheets = usd["spend"]["sheets"]
    assert sheets["total_spend"] == "15.11"  # 10.10 + 5.005 → 15.105 ROUND_HALF_UP = 15.11 (không cộng VND)
    assert [b["name"] for b in usd["smit"]["bm_spend"]] == ["BM Hai"]
    assert usd["smit"]["bm_spend"][0]["spend"] == "77.70"


def test_empty_sources_do_not_block_each_other(ctx):
    seed_smit(ctx.db)
    body = get(ctx).json()
    assert body["spend"]["sheets"]["has_data"] is False and body["spend"]["sheets"]["trend"] == []
    assert body["smit"]["has_data"] is True
    assert body["materials"]["has_data"] is False


def test_staff_cannot_read_analytics_or_materials_pnl(ctx):
    assert get(ctx, user=ctx.staff).status_code == 403
    assert ctx.client.get("/api/v1/analytics/overview", params={"days": 30, "currency": "VND"}).status_code in (401, 403)


def test_bad_days_rejected(ctx):
    assert get(ctx, days=45).status_code == 400
