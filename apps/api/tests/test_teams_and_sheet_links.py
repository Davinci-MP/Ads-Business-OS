"""Kiểm thử Đa Công ty / Đa Team (manage_full_team), đồng bộ Link Tab (#gid=...) và link view Telegram."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.connectors.sheets import GoogleSheetsConnector, SheetsAuthError
from app.db import get_db
from app.main import app
from app.models.ad_account import AdAccount
from app.models.campaign import Campaign, RECOGNITION_CONFIRMED
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.models.spend import DATA_VERIFIED, SOURCE_META_API, SpendSnapshot
from app.models.staff import StaffCustomerAssignment, StaffMember
from app.models.team import StaffTeamAssignment, Team
from app.models.telegram import TelegramBotConfig
from app.services.daily_customer_report import build_customer_daily_report, format_customer_daily_report_html
from app.services.telegram_bot import TelegramBotAgent


def test_manage_full_team_auto_includes_new_customers_override_and_telegram_scope(db):
    tg_cfg = TelegramBotConfig(
        admin_chat_id="1000",
        allowed_chat_ids="1000",
        is_active=True,
    )
    db.add(tg_cfg)

    c_lock = Customer(name="TEAM_LOCK_01", fee_rate=Decimal("0.0500"), is_active=True)
    db.add(c_lock)
    db.flush()

    acc_lock = AdAccount(meta_ad_account_id="act_888001", name="TK TEAM LOCK", timezone_name="Asia/Ho_Chi_Minh", status="ACTIVE")
    db.add(acc_lock)
    db.flush()

    camp_lock = Campaign(
        meta_campaign_id="cmp_team_lock_1",
        ad_account_id=acc_lock.id,
        customer_id=c_lock.id,
        name="Camp TEAM LOCK",
        recognition_status=RECOGNITION_CONFIRMED,
        report_period_start=date(2026, 11, 1),
        report_period_end=date(2026, 11, 20),
    )
    db.add(camp_lock)
    db.flush()
    db.add(
        SpendSnapshot(
            campaign_id=camp_lock.id,
            snapshot_at=datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc),
            spend_amount=Decimal("1000.00"),
            currency="USD",
            source=SOURCE_META_API,
            data_status=DATA_VERIFIED,
        )
    )
    db.commit()

    staff_id = None
    team_id = None
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        team_res = client.post(
            "/api/v1/teams",
            json={"name": "Team VexTech 01", "company_name": "VexTech LLC", "is_active": True},
        )
        assert team_res.status_code == 201
        team_id = team_res.json()["id"]

        put_custs = client.put(
            f"/api/v1/teams/{team_id}/customers",
            json={"customer_ids": [c_lock.id]},
        )
        assert put_custs.status_code == 200

        staff_res = client.post(
            "/api/v1/staff-crm",
            json={
                "name": "Leader An Team",
                "role_title": "Leader",
                "joined_at": "2026-11-01",
                "base_salary": "600.00",
                "telegram_chat_id": "999001",
                "telegram_username": "@leader_an",
            },
        )
        assert staff_res.status_code == 201
        staff_id = staff_res.json()["id"]

        # Gán Leader An quản lý toàn bộ Team với 20% trên phí dịch vụ
        assign_team = client.put(
            f"/api/v1/staff-crm/{staff_id}/teams",
            json={
                "team_assignments": [
                    {
                        "team_id": team_id,
                        "manage_full_team": True,
                        "commission_basis": "ON_SERVICE_FEE",
                        "commission_rate": "0.2000",
                    }
                ]
            },
        )
        assert assign_team.status_code == 200

        # Thêm khách mới HUNTER vào Team SAU KHI đã gán nhân viên
        c_hunter = Customer(name="TEAM_HUNTER_01", fee_rate=Decimal("0.0400"), team_id=team_id, is_active=True)
        db.add(c_hunter)
        db.flush()
        acc_hunter = AdAccount(meta_ad_account_id="act_888002", name="TK TEAM HUNTER", timezone_name="Asia/Ho_Chi_Minh", status="ACTIVE")
        db.add(acc_hunter)
        db.flush()
        camp_hunter = Campaign(
            meta_campaign_id="cmp_team_hunter_1",
            ad_account_id=acc_hunter.id,
            customer_id=c_hunter.id,
            name="Camp TEAM HUNTER",
            recognition_status=RECOGNITION_CONFIRMED,
            report_period_start=date(2026, 11, 1),
            report_period_end=date(2026, 11, 20),
        )
        db.add(camp_hunter)
        db.flush()
        db.add(
            SpendSnapshot(
                campaign_id=camp_hunter.id,
                snapshot_at=datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc),
                spend_amount=Decimal("2000.00"),
                currency="USD",
                source=SOURCE_META_API,
                data_status=DATA_VERIFIED,
            )
        )
        db.commit()

        # Khi cập nhật khách hàng của Team, nhân viên quản lý toàn bộ Team tự động nhận HUNTER
        sync_put = client.put(
            f"/api/v1/teams/{team_id}/customers",
            json={"customer_ids": [c_lock.id, c_hunter.id]},
        )
        assert sync_put.status_code == 200

        detail = client.get(f"/api/v1/staff-crm/{staff_id}?month=2026-11")
        assert detail.status_code == 200
        body = detail.json()
        # LOCK: 1000 * 5% = 50 * 20% = 10.00
        # HUNTER: 2000 * 4% = 80 * 20% = 16.00
        # Tổng hoa hồng = 26.00; tổng thu nhập = 626.00
        assert body["income"]["customers_count"] == 2
        assert body["income"]["total_commission"] == "26.00"
        assert body["income"]["total_income"] == "626.00"
        assert all(c["source"] == "TEAM" for c in body["customers"])

        # Kiểm tra scope Telegram đã tự động chứa cả LOCK và HUNTER
        db.refresh(tg_cfg)
        scopes = json.loads(tg_cfg.staff_customer_scope or "{}")
        assert set(scopes["999001"]["customer_ids"]) == {c_lock.id, c_hunter.id}

        # Kiểm tra ghi đè % riêng cho HUNTER (30% trên phí dịch vụ -> 80 * 30% = 24.00)
        override_res = client.put(
            f"/api/v1/staff-crm/{staff_id}/customers",
            json={
                "assignments": [
                    {
                        "customer_id": c_hunter.id,
                        "acquisition_type": "STAFF_BROUGHT",
                        "commission_basis": "ON_SERVICE_FEE",
                        "commission_rate": "0.3000",
                    }
                ]
            },
        )
        assert override_res.status_code == 200
        detail2 = client.get(f"/api/v1/staff-crm/{staff_id}?month=2026-11").json()
        assert detail2["income"]["total_commission"] == "34.00"
        row_hunter = next(r for r in detail2["customers"] if r["customer_id"] == c_hunter.id)
        row_lock = next(r for r in detail2["customers"] if r["customer_id"] == c_lock.id)
        assert row_hunter["source"] == "DIRECT"
        assert row_hunter["commission_amount"] == "24.00"
        assert row_lock["source"] == "TEAM"
        assert row_lock["commission_amount"] == "10.00"
    finally:
        client.close()
        app.dependency_overrides.clear()
        # Cô lập dữ liệu test để không ảnh hưởng test_staff_crm.py chạy sau
        if staff_id is not None:
            db.query(StaffCustomerAssignment).filter(StaffCustomerAssignment.staff_id == staff_id).delete()
            db.query(StaffTeamAssignment).filter(StaffTeamAssignment.staff_id == staff_id).delete()
            db.query(StaffMember).filter(StaffMember.id == staff_id).delete()
        if team_id is not None:
            db.query(Customer).filter(Customer.team_id == team_id).update({"team_id": None, "is_active": False})
            db.query(Team).filter(Team.id == team_id).delete()
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()


def test_sync_team_sheet_links_skips_hidden_tabs_and_respects_locked_urls(db, monkeypatch):
    monkeypatch.setattr(
        GoogleSheetsConnector,
        "list_sheets",
        lambda self: [
            {"sheet_id": 111, "title": "TEAM_SYNC_LOCK T11", "hidden": False},
            {"sheet_id": 222, "title": "TEAM_SYNC_HIDDEN T11", "hidden": True},
            {"sheet_id": 333, "title": "TEAM_SYNC_LOCKED T11", "hidden": False},
        ],
    )

    team_id = None
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        team_res = client.post(
            "/api/v1/teams",
            json={
                "name": "Team Alpha Sync 01",
                "sheet_url": "https://docs.google.com/spreadsheets/d/1TeamSheetAbcDefGhiJkLmNoPqRs999/edit",
                "is_active": True,
            },
        )
        assert team_res.status_code == 201
        team_id = team_res.json()["id"]

        c_lock = Customer(name="TEAM_SYNC_LOCK", team_id=team_id, is_active=True)
        c_hidden = Customer(name="TEAM_SYNC_HIDDEN", team_id=team_id, is_active=True)
        c_locked = Customer(
            name="TEAM_SYNC_LOCKED",
            team_id=team_id,
            public_sheet_url="https://docs.google.com/spreadsheets/d/CUSTOM_MANUAL/edit#gid=777",
            public_sheet_url_source="MANUAL",
            public_sheet_url_locked=True,
            is_active=True,
        )
        db.add_all([c_lock, c_hidden, c_locked])
        db.commit()

        sync_res = client.post(f"/api/v1/teams/{team_id}/sync-sheet-links?month=11")
        assert sync_res.status_code == 200
        payload = sync_res.json()
        assert payload["status"] == "OK"
        assert payload["visible_tabs_count"] == 2
        assert payload["updated"] == 1
        assert payload["skipped_locked"] == 1
        assert "TEAM_SYNC_HIDDEN" in payload["unmatched_customers"]

        db.refresh(c_lock)
        db.refresh(c_hidden)
        db.refresh(c_locked)
        assert c_lock.public_sheet_url == "https://docs.google.com/spreadsheets/d/1TeamSheetAbcDefGhiJkLmNoPqRs999/edit#gid=111"
        assert c_lock.public_sheet_url_source == "TEAM_AUTO"
        assert c_hidden.public_sheet_url is None
        assert c_locked.public_sheet_url == "https://docs.google.com/spreadsheets/d/CUSTOM_MANUAL/edit#gid=777"
    finally:
        client.close()
        app.dependency_overrides.clear()
        if team_id is not None:
            db.query(Customer).filter(Customer.team_id == team_id).update({"team_id": None, "is_active": False})
            db.query(Team).filter(Team.id == team_id).delete()
        db.commit()


def test_telegram_daily_report_balance_and_missing_sheet_warning(db, monkeypatch):
    db.query(Customer).update({"is_active": False})
    db.flush()

    now_vn = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    now_utc = now_vn.astimezone(timezone.utc)
    period = now_vn.strftime("%Y-%m")

    monkeypatch.setattr(
        "app.services.customer_sheets.read_customer_direct_sheet_tab",
        lambda customer, period=None, connector=None: {
            "tab": {
                "sheet_id": 456,
                "title": f"TG_LINK_OK T{now_vn.month}",
                "tab_source_totals": {
                    "spend_vnd": {"value": "15000000"},
                    "current_balance": {"value": "5000000"},
                },
                "daily": [{"business_date": now_vn.date().isoformat()}],
                "account_rows": [],
            },
            "spreadsheet_id": "1TeamSheetXyzAbCdEfGhIjKlMnOpQr",
            "gid": 456,
            "tab_title": f"TG_LINK_OK T{now_vn.month}",
            "read_at": now_utc,
            "public_sheet_url": customer.public_sheet_url,
        },
    )

    c_with_link = Customer(
        name="TG_LINK_OK",
        telegram_chat_id="88001",
        telegram_username="has_gid_user",
        public_sheet_url="https://docs.google.com/spreadsheets/d/TEAM_SHEET_XYZ/edit#gid=456",
        public_sheet_url_source="TEAM_AUTO",
        is_active=True,
    )
    c_no_link = Customer(
        name="TG_LINK_NONE",
        telegram_chat_id="88002",
        telegram_username="no_link_user",
        public_sheet_url=None,
        sheet_url=None,
        is_active=True,
    )
    db.add_all([c_with_link, c_no_link])
    db.flush()

    existing_src = db.scalar(select(SheetReportSource).where(SheetReportSource.period == period))
    if existing_src is None:
        src = SheetReportSource(
            period=period,
            spreadsheet_id="INTERNAL_TEAM_SHEET",
            name=f"Báo cáo {period}",
            mapping_version="v1",
            mapping_config={},
            active=True,
            sync_enabled=False,
        )
        db.add(src)
        db.flush()
    else:
        src = existing_src
        src.active = True

    snap = SheetReportSnapshot(
        source_id=src.id,
        read_at=now_utc,
        mapping_version="v1",
        mapping_config={},
        quality="READY",
        report={
            "status": "READY",
            "customers": [
                {
                    "sheet_id": 456,
                    "title": f"TG_LINK_OK T{now_vn.month}",
                    "tab_source_totals": {
                        "spend_vnd": {"value": "15000000"},
                        "current_balance": {"value": "5000000"},
                    },
                    "daily": [{"business_date": now_vn.date().isoformat()}],
                    "account_rows": [],
                }
            ],
        },
    )
    db.add(snap)
    link_row = SheetReportCustomerLink(
        source_id=src.id,
        customer_id=c_with_link.id,
        sheet_id=456,
        source_title=f"TG_LINK_OK T{now_vn.month}",
        active=True,
    )
    db.add(link_row)
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    try:
        # 1. Daily customer report HTML phải dùng link #gid từ public_sheet_url
        report_data = build_customer_daily_report(db, c_with_link, now=now_utc, sync_sheet=False)
        assert report_data["has_sheet_url"] is True
        assert report_data["sheet_url"] == "https://docs.google.com/spreadsheets/d/TEAM_SHEET_XYZ/edit#gid=456"
        html_msg = format_customer_daily_report_html(report_data)
        assert '• 🔗 Link bảng sheet: <a href="https://docs.google.com/spreadsheets/d/TEAM_SHEET_XYZ/edit#gid=456">Mở Google Sheet</a>' in html_msg

        # 2. /balance phải hiển thị link view Sheet của khách hàng
        bot = TelegramBotAgent()
        balance_msg = bot._customer_balance_text(db, c_with_link)
        assert '• 🔗 Link bảng sheet: <a href="https://docs.google.com/spreadsheets/d/TEAM_SHEET_XYZ/edit#gid=456">Mở Google Sheet</a>' in balance_msg

        # 3. Khách thiếu link không thuộc danh sách đủ điều kiện báo cáo ngày.
        client = TestClient(app)
        res = client.get("/api/v1/telegram/daily-report/config")
        assert res.status_code == 200
        elig = res.json()["eligible_customers"]
        by_name = {item["name"]: item for item in elig}
        assert by_name["TG_LINK_OK"]["missing_sheet_link"] is False
        assert by_name["TG_LINK_OK"]["sheet_view_url"] == "https://docs.google.com/spreadsheets/d/TEAM_SHEET_XYZ/edit#gid=456"
        assert "TG_LINK_NONE" not in by_name
        client.close()
    finally:
        app.dependency_overrides.clear()
        db.query(SheetReportCustomerLink).filter(SheetReportCustomerLink.id == link_row.id).delete()
        db.query(SheetReportSnapshot).filter(SheetReportSnapshot.id == snap.id).delete()
        if existing_src is None:
            db.query(SheetReportSource).filter(SheetReportSource.id == src.id).delete()
        c_with_link.is_active = False
        c_no_link.is_active = False
        db.commit()


def test_remove_customer_from_team_via_put_and_delete_updates_telegram_scope(db):
    tg_cfg = TelegramBotConfig(admin_chat_id="1000", allowed_chat_ids="1000", is_active=True)
    db.add(tg_cfg)
    c1 = Customer(name="RM_CUST_1", is_active=True)
    c2 = Customer(name="RM_CUST_2", is_active=True)
    db.add_all([c1, c2])
    db.commit()

    team_id = None
    staff_id = None
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        team_id = client.post("/api/v1/teams", json={"name": "Team Remove Test"}).json()["id"]
        client.put(f"/api/v1/teams/{team_id}/customers", json={"customer_ids": [c1.id, c2.id]})

        staff_id = client.post(
            "/api/v1/staff-crm",
            json={
                "name": "Staff Remove Test",
                "role_title": "CSKH",
                "base_salary": "100.00",
                "telegram_chat_id": "999002",
                "telegram_username": "@staff_rm",
            },
        ).json()["id"]
        client.put(
            f"/api/v1/staff-crm/{staff_id}/teams",
            json={
                "team_assignments": [
                    {
                        "team_id": team_id,
                        "manage_full_team": True,
                        "commission_basis": "ON_SERVICE_FEE",
                        "commission_rate": "0.1000",
                    }
                ]
            },
        )

        # 1. Bỏ tick c2 qua PUT /teams/{id}/customers -> c2.team_id thành None & scope mất c2
        put_res = client.put(f"/api/v1/teams/{team_id}/customers", json={"customer_ids": [c1.id]})
        assert put_res.status_code == 200
        db.refresh(c2)
        db.refresh(tg_cfg)
        assert c2.team_id is None
        scopes1 = json.loads(tg_cfg.staff_customer_scope or "{}")
        assert scopes1["999002"]["customer_ids"] == [c1.id]

        # 2. Gỡ lẻ c1 qua DELETE /teams/{id}/customers/{c1.id}
        del_res = client.delete(f"/api/v1/teams/{team_id}/customers/{c1.id}")
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "REMOVED"
        db.refresh(c1)
        db.refresh(tg_cfg)
        assert c1.team_id is None
        scopes2 = json.loads(tg_cfg.staff_customer_scope or "{}")
        assert scopes2.get("999002", {}).get("customer_ids", []) == []
        client.close()
    finally:
        app.dependency_overrides.clear()
        if staff_id is not None:
            db.query(StaffTeamAssignment).filter(StaffTeamAssignment.staff_id == staff_id).delete()
            db.query(StaffMember).filter(StaffMember.id == staff_id).delete()
        if team_id is not None:
            db.query(Team).filter(Team.id == team_id).delete()
        db.query(Customer).filter(Customer.id.in_([c1.id, c2.id])).update({"team_id": None, "is_active": False})
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()


def test_sync_team_sheet_links_variants_and_google_api_error_not_swallowed(db, monkeypatch):
    monkeypatch.setattr(
        GoogleSheetsConnector,
        "list_sheets",
        lambda self: [
            {"sheet_id": 101, "title": "VAR_ALPHA T11/2026", "hidden": False},
            {"sheet_id": 102, "title": "T11 - VAR_BETA", "hidden": False},
            {"sheet_id": 103, "title": "VAR_GAMMA", "hidden": False},
            {"sheet_id": 104, "title": "VAR_ALPHA T10", "hidden": False},
            {"sheet_id": 105, "title": "HIDDEN_TAB T11", "hidden": True},
        ],
    )

    team_id = None
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        team_id = client.post(
            "/api/v1/teams",
            json={
                "name": "Team Variants Sync",
                "sheet_url": "https://docs.google.com/spreadsheets/d/1VariantsSheetIdAbCdEfGhIjKlMnOpQr/edit",
            },
        ).json()["id"]

        c_a = Customer(name="VAR_ALPHA", team_id=team_id, is_active=True)
        c_b = Customer(name="VAR_BETA", team_id=team_id, is_active=True)
        c_c = Customer(name="VAR_GAMMA", team_id=team_id, is_active=True)
        db.add_all([c_a, c_b, c_c])
        db.commit()

        res = client.post(f"/api/v1/teams/{team_id}/sync-sheet-links?month=11")
        assert res.status_code == 200
        body = res.json()
        assert body["matched"] == 3
        assert body["hidden_tabs_skipped"] == 1
        assert "VAR_ALPHA T11/2026" in body["visible_tab_titles"]

        db.refresh(c_a)
        db.refresh(c_b)
        db.refresh(c_c)
        # VAR_ALPHA phải ưu tiên T11 (101) thay vì T10 (104)
        assert c_a.public_sheet_url.endswith("#gid=101")
        assert c_b.public_sheet_url.endswith("#gid=102")
        assert c_c.public_sheet_url.endswith("#gid=103")

        # Kiểm tra không nuốt lỗi Google API khi thiếu quyền (SheetsAuthError -> HTTP 403)
        def _raise_auth(self):
            raise SheetsAuthError("403 The caller does not have permission")

        monkeypatch.setattr(GoogleSheetsConnector, "list_sheets", _raise_auth)
        err_res = client.post(f"/api/v1/teams/{team_id}/sync-sheet-links?month=11")
        assert err_res.status_code == 403
        assert "Service Account" in err_res.json()["detail"]
        client.close()
    finally:
        app.dependency_overrides.clear()
        if team_id is not None:
            db.query(Customer).filter(Customer.team_id == team_id).update({"team_id": None, "is_active": False})
            db.query(Team).filter(Team.id == team_id).delete()
        db.commit()


def test_sync_team_sheet_links_auto_assigns_unassigned_customers_and_reports_conflicts_and_new_tabs(db, monkeypatch):
    monkeypatch.setattr(
        GoogleSheetsConnector,
        "list_sheets",
        lambda self: [
            {"sheet_id": 201, "title": "NIN T11", "hidden": False},
            {"sheet_id": 202, "title": "JACK T11/2026", "hidden": False},
            {"sheet_id": 203, "title": "OTHER_TEAM_CUST T11", "hidden": False},
            {"sheet_id": 204, "title": "BRAND_NEW_TAB T11", "hidden": False},
        ],
    )

    tg_cfg = TelegramBotConfig(admin_chat_id="1000", allowed_chat_ids="1000", is_active=True)
    db.add(tg_cfg)
    db.flush()

    team_id = None
    other_team_id = None
    staff_id = None
    c_nin = None
    c_jack = None

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        team_id = client.post(
            "/api/v1/teams",
            json={
                "name": "Team Auto Pull",
                "sheet_url": "https://docs.google.com/spreadsheets/d/1AutoPullTeamSheetIdAbCdEfGhIjKlMn/edit",
            },
        ).json()["id"]
        other_team_id = client.post(
            "/api/v1/teams",
            json={"name": "Team Other Protected"},
        ).json()["id"]

        c_nin = Customer(name="NIN", team_id=None, is_active=True)
        c_jack = Customer(name="JACK", team_id=None, is_active=True)
        c_other = Customer(name="OTHER_TEAM_CUST", team_id=other_team_id, is_active=True)
        db.add_all([c_nin, c_jack, c_other])
        db.commit()

        staff_id = client.post(
            "/api/v1/staff-crm",
            json={
                "name": "Leader Auto Pull",
                "role_title": "Leader",
                "base_salary": "100.00",
                "telegram_chat_id": "999003",
                "telegram_username": "@leader_autopull",
            },
        ).json()["id"]
        client.put(
            f"/api/v1/staff-crm/{staff_id}/teams",
            json={
                "team_assignments": [
                    {
                        "team_id": team_id,
                        "manage_full_team": True,
                        "commission_basis": "ON_SERVICE_FEE",
                        "commission_rate": "0.1500",
                    }
                ]
            },
        )

        res = client.post(f"/api/v1/teams/{team_id}/sync-sheet-links?month=11")
        assert res.status_code == 200
        body = res.json()
        assert body["auto_added_customers"] == 2
        assert set(body["auto_added_names"]) == {"NIN", "JACK"}
        assert body["matched"] == 2

        db.refresh(c_nin)
        db.refresh(c_jack)
        db.refresh(c_other)
        db.refresh(tg_cfg)
        assert c_nin.team_id == team_id
        assert c_nin.public_sheet_url.endswith("#gid=201")
        assert c_jack.team_id == team_id
        assert c_jack.public_sheet_url.endswith("#gid=202")
        # Khách ở Team khác không bị cướp sang Team mới
        assert c_other.team_id == other_team_id
        assert len(body["team_conflicts"]) == 1
        assert body["team_conflicts"][0]["customer_name"] == "OTHER_TEAM_CUST"
        assert body["team_conflicts"][0]["current_team_id"] == other_team_id
        # Tab mới hoàn toàn chưa có trong DB nằm ở unmatched_tabs
        assert len(body["unmatched_tabs"]) == 1
        assert body["unmatched_tabs"][0]["parsed_name"] == "BRAND_NEW_TAB"
        assert body["unmatched_tabs"][0]["gid"] == 204
        # Telegram scope của nhân viên manage_full_team được tự động cập nhật
        scopes = json.loads(tg_cfg.staff_customer_scope or "{}")
        assert set(scopes["999003"]["customer_ids"]) == {c_nin.id, c_jack.id}
        client.close()
    finally:
        app.dependency_overrides.clear()
        if staff_id is not None:
            db.query(StaffTeamAssignment).filter(StaffTeamAssignment.staff_id == staff_id).delete()
            db.query(StaffMember).filter(StaffMember.id == staff_id).delete()
        if c_nin is not None and c_jack is not None:
            db.query(Customer).filter(Customer.id.in_([c_nin.id, c_jack.id])).update({"team_id": None, "is_active": False})
        if other_team_id is not None:
            db.query(Customer).filter(Customer.team_id == other_team_id).update({"team_id": None, "is_active": False})
            db.query(Team).filter(Team.id == other_team_id).delete()
        if team_id is not None:
            db.query(Team).filter(Team.id == team_id).delete()
        db.query(TelegramBotConfig).filter(TelegramBotConfig.id == tg_cfg.id).delete()
        db.commit()


def test_balance_and_daily_report_read_direct_from_team_public_sheet_url_without_internal_source(db, monkeypatch):
    db.query(Customer).update({"is_active": False})
    db.query(SheetReportSource).delete()
    db.flush()

    now_vn = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    now_utc = now_vn.astimezone(timezone.utc)
    team_url = "https://docs.google.com/spreadsheets/d/1TeamPublicSheetAbCdEfGhIjKlMnOp/edit#gid=999"

    cust = Customer(
        name="TEST_35",
        telegram_chat_id="35001",
        telegram_username="test_35_user",
        public_sheet_url=team_url,
        public_sheet_url_source="TEAM_AUTO",
        is_active=True,
    )
    db.add(cust)
    db.commit()

    def _fake_read_direct(customer, period=None, connector=None):
        assert customer.id == cust.id
        return {
            "tab": {
                "sheet_id": 999,
                "title": "TEST T12",
                "tab_source_totals": {
                    "spend_vnd": {"value": "25000000"},
                    "current_balance": {"value": "7500000"},
                },
                "daily": [{"business_date": now_vn.date().isoformat()}],
                "account_rows": [],
            },
            "spreadsheet_id": "1TeamPublicSheetAbCdEfGhIjKlMnOp",
            "gid": 999,
            "tab_title": "TEST T12",
            "read_at": now_utc,
            "public_sheet_url": team_url,
        }

    monkeypatch.setattr("app.services.customer_sheets.read_customer_direct_sheet_tab", _fake_read_direct)
    monkeypatch.setattr("app.services.customer_sheets.read_customer_public_month_tab", _fake_read_direct)  # D-124
    monkeypatch.setattr("app.services.customer_sheets.prefetch_direct_sheet_tabs", lambda *a, **kw: {})

    try:
        # 1. /balance đọc trực tiếp từ tab gid=999 dù không có SheetReportSource nội bộ
        bot = TelegramBotAgent()
        balance_msg = bot._customer_balance_text(db, cust)
        assert "25,000,000 đ" in balance_msg
        assert "7,500,000 đ" in balance_msg
        assert team_url in balance_msg

        # 2. Báo cáo hàng ngày đọc trực tiếp từ tab gid=999 và trả đúng link #gid=999
        report = build_customer_daily_report(db, cust, now=now_utc, sync_sheet=False)
        assert report["month_spend"] == "25,000,000 đ"
        assert report["month_balance"] == "7,500,000 đ"
        assert report["sheet_url"] == team_url
        html_msg = format_customer_daily_report_html(report)
        assert team_url in html_msg
    finally:
        db.query(Customer).filter(Customer.id == cust.id).delete()
        db.commit()
