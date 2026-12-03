"""Kiểm thử CRM Quản lý Nhân viên: hồ sơ, phân công khách hàng, tính lương/hoa hồng Decimal & đồng bộ Telegram scope."""

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.models.ad_account import AdAccount
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.models.spend import DATA_VERIFIED, SOURCE_META_API, SpendSnapshot
from app.models.telegram import TelegramBotConfig
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.via_manager import encrypt_via_credentials


def test_staff_crm_tinh_hoa_hong_decimal_khach_moi_va_dong_bo_telegram_scope(db):
    # Cấu hình Telegram Bot sẵn để kiểm tra đồng bộ scope tự động
    tg_cfg = TelegramBotConfig(
        admin_chat_id="1000",
        allowed_chat_ids="1000",
        is_active=True,
    )
    db.add(tg_cfg)

    joker = Customer(name="JOKER", fee_rate=Decimal("0.0400"), is_active=True)
    alex = Customer(name="ALEX", fee_rate=Decimal("0.0500"), is_active=True)
    db.add_all([joker, alex])
    db.flush()

    acc_joker = AdAccount(meta_ad_account_id="act_111111", name="TK JOKER", timezone_name="Asia/Ho_Chi_Minh", status="ACTIVE")
    acc_alex = AdAccount(meta_ad_account_id="act_222222", name="TK ALEX", timezone_name="Asia/Ho_Chi_Minh", status="ACTIVE")
    db.add_all([acc_joker, acc_alex])
    db.flush()

    camp_joker = Campaign(
        meta_campaign_id="cmp_joker_1",
        ad_account_id=acc_joker.id,
        customer_id=joker.id,
        name="Camp JOKER",
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_start=date(2026, 11, 1),
        report_period_end=date(2026, 11, 15),
    )
    camp_alex = Campaign(
        meta_campaign_id="cmp_alex_1",
        ad_account_id=acc_alex.id,
        customer_id=alex.id,
        name="Camp ALEX",
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_start=date(2026, 11, 1),
        report_period_end=date(2026, 11, 20),
    )
    db.add_all([camp_joker, camp_alex])
    db.flush()

    db.add_all([
        SpendSnapshot(
            campaign_id=camp_joker.id,
            snapshot_at=datetime(2026, 11, 15, 10, 0, tzinfo=timezone.utc),
            spend_amount=Decimal("1000.00"),
            currency="USD",
            source=SOURCE_META_API,
            data_status=DATA_VERIFIED,
        ),
        SpendSnapshot(
            campaign_id=camp_alex.id,
            snapshot_at=datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
            spend_amount=Decimal("2000.00"),
            currency="USD",
            source=SOURCE_META_API,
            data_status=DATA_VERIFIED,
        ),
    ])
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        created = client.post(
            "/api/v1/staff-crm",
            json={
                "name": "Sale Minh",
                "role_title": "Sale",
                "joined_at": "2026-11-01",
                "base_salary": "500.00",
                "telegram_chat_id": "777888",
                "telegram_username": "@sale_minh",
            },
        )
        assert created.status_code == 201
        staff_id = created.json()["id"]

        # Gán JOKER (NV mang về trong tháng 2026-11, 25% trên phí dịch vụ)
        # và ALEX (Công ty giao, 1.5% trên chi tiêu Meta)
        assign_res = client.put(
            f"/api/v1/staff-crm/{staff_id}/customers",
            json={
                "assignments": [
                    {
                        "customer_id": joker.id,
                        "acquisition_type": "STAFF_BROUGHT",
                        "commission_basis": "ON_SERVICE_FEE",
                        "commission_rate": "0.2500",
                        "effective_from": "2026-11-05",
                    },
                    {
                        "customer_id": alex.id,
                        "acquisition_type": "COMPANY_ASSIGNED",
                        "commission_basis": "ON_SPEND",
                        "commission_rate": "0.0150",
                        "effective_from": "2026-11-01",
                    },
                ]
            },
        )
        assert assign_res.status_code == 200
        assert assign_res.json()["assigned_count"] == 2

        # Kiểm tra tính toán Decimal:
        # JOKER: spend 1000.00 * 4% fee = 40.00 service_fee -> 40.00 * 25% = 10.00 commission
        # ALEX: spend 2000.00 * 1.5% = 30.00 commission
        # Tổng hoa hồng = 40.00; Lương cứng = 500.00; Tổng thu nhập = 540.00; Khách mới NV mang về = 1
        detail = client.get(f"/api/v1/staff-crm/{staff_id}?month=2026-11")
        assert detail.status_code == 200
        body = detail.json()
        assert body["income"]["base_salary"] == "500.00"
        assert body["income"]["total_commission"] == "40.00"
        assert body["income"]["total_income"] == "540.00"
        assert body["income"]["customers_count"] == 2
        assert body["income"]["new_brought_count"] == 1

        joker_row = next(r for r in body["customers"] if r["customer_id"] == joker.id)
        assert joker_row["service_fee"] == "40.00"
        assert joker_row["commission_amount"] == "10.00"
        assert joker_row["is_new_this_month"] is True

        alex_row = next(r for r in body["customers"] if r["customer_id"] == alex.id)
        assert alex_row["commission_amount"] == "30.00"
        assert alex_row["is_new_this_month"] is False

        # Kiểm tra danh sách tổng hợp GET /api/v1/staff-crm?month=2026-11
        overview = client.get("/api/v1/staff-crm?month=2026-11").json()
        assert overview["summary"]["active_staff_count"] == 1
        assert overview["summary"]["managed_customers_count"] == 2
        assert overview["summary"]["new_brought_customers_count"] == 1
        assert overview["summary"]["total_payroll_estimated"] == "540.00"

        # Kiểm tra đồng bộ sang TelegramBotConfig.staff_customer_scope
        db.refresh(tg_cfg)
        scope = json.loads(tg_cfg.staff_customer_scope or "{}")
        assert scope["777888"]["name"] == "Sale Minh"
        assert scope["777888"]["customer_ids"] == sorted([joker.id, alex.id])
        assert "777888" in (tg_cfg.allowed_chat_ids or "")
    finally:
        client.close()
        app.dependency_overrides.clear()


def test_staff_crm_uu_tien_sheet_ky_va_fallback_synced_ad_account(isolated_db):
    db = isolated_db
    # The shared test DB can contain orphan synced rows after other fixtures delete customers.
    xinzhao = Customer(id=uuid4().int % 100_000_000 + 1_000_000_000, name="XINZHAO", fee_rate=Decimal("0.0400"), is_active=True)
    fallback_cust = Customer(id=uuid4().int % 100_000_000 + 1_200_000_000, name="FALLBACK_SYNCED", fee_rate=Decimal("0.0400"), is_active=True)
    db.add_all([xinzhao, fallback_cust])
    db.flush()

    # Nguồn Sheet kỳ 2026-11 cho XINZHAO
    src = SheetReportSource(
        period="2026-11",
        spreadsheet_id="sheet_xinzhao_11",
        name="Báo cáo 11/2026",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.flush()
    snap = SheetReportSnapshot(
        source_id=src.id,
        read_at=datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc),
        mapping_version="v1",
        mapping_config={},
        quality="READY",
        report={
            "status": "READY",
            "customers": [
                {
                    "sheet_id": 555,
                    "source_sheet": "XINZHAO",
                    "tab_source_totals": {
                        "spend_vnd": {"value": "39125222"},
                        "fee": {"value": "1565008.88"},
                    },
                }
            ],
        },
    )
    db.add(snap)
    db.add(
        SheetReportCustomerLink(
            source_id=src.id,
            sheet_id=555,
            source_title="XINZHAO",
            customer_id=xinzhao.id,
            active=True,
        )
    )

    # FALLBACK_SYNCED chỉ có SyncedAdAccount.amount_spent (không có Sheet, không có Campaign)
    via = ViaProfile(
        uid="8877665544",
        profile_name="VIA Staff Fallback",
        profile_dir="profiles/fb_staff",
        user_agent="UA",
        encrypted_credentials=encrypt_via_credentials({"access_token": "EAAQstafffb"}),
        token_status="ACTIVE",
    )
    db.add(via)
    db.flush()
    db.add(
        SyncedAdAccount(
            via_profile_id=via.id,
            customer_id=fallback_cust.id,
            act_id="5550001112",
            name="TK Fallback",
            status_dot="LIVE",
            currency="VND",
            amount_spent=Decimal("10000000.00"),
        )
    )
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        staff_res = client.post(
            "/api/v1/staff-crm",
            json={"name": "Sale Xinzhao", "base_salary": "0.00"},
        )
        assert staff_res.status_code == 201
        staff_id = staff_res.json()["id"]

        # Gán XINZHAO (1% trên chi tiêu: 0.0100) và FALLBACK_SYNCED (25% trên phí dịch vụ: 0.2500)
        assign = client.put(
            f"/api/v1/staff-crm/{staff_id}/customers",
            json={
                "assignments": [
                    {
                        "customer_id": xinzhao.id,
                        "acquisition_type": "COMPANY_ASSIGNED",
                        "commission_basis": "ON_SPEND",
                        "commission_rate": "0.0100",
                    },
                    {
                        "customer_id": fallback_cust.id,
                        "acquisition_type": "COMPANY_ASSIGNED",
                        "commission_basis": "ON_SERVICE_FEE",
                        "commission_rate": "0.2500",
                    },
                ]
            },
        )
        assert assign.status_code == 200

        detail = client.get(f"/api/v1/staff-crm/{staff_id}?month=2026-11").json()
        xz_row = next(r for r in detail["customers"] if r["customer_id"] == xinzhao.id)
        assert xz_row["spend"] == "39125222.00"
        assert xz_row["service_fee"] == "1565008.88"
        assert xz_row["commission_amount"] == "391252.22"  # 39,125,222 * 1%

        fb_row = next(r for r in detail["customers"] if r["customer_id"] == fallback_cust.id)
        assert fb_row["spend"] == "10000000.00"
        assert fb_row["service_fee"] == "400000.00"  # 10,000,000 * 4%
        assert fb_row["commission_amount"] == "100000.00"  # 400,000 * 25%
        assert fb_row["live_accounts"] == 1
    finally:
        client.close()
        app.dependency_overrides.clear()
