"""Kiểm thử đọc cột C4:C trên Google Sheet và tự động đối chiếu/gán TKQC cho khách hàng."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.customer_sheets import (
    extract_c4_act_ids_from_tab,
    get_customer_c4_suggestions,
    normalize_act_id,
    sync_customer_ad_accounts_from_sheets,
)
from app.services.via_manager import encrypt_via_credentials


def test_normalize_act_id_va_extract_c4():
    assert normalize_act_id("1234567890") == "1234567890"
    assert normalize_act_id(" 'act_1234567890' ") == "1234567890"
    assert normalize_act_id("ACT_98765432") == "98765432"
    assert normalize_act_id("Tổng cộng") is None
    assert normalize_act_id("12345") is None
    assert normalize_act_id("") is None

    tab = {
        "account_rows": [
            {"row_number": 3, "account_id": "1111111111"},  # dòng tiêu đề (<4) -> bỏ qua
            {"row_number": 4, "account_id": "act_2222222222"},
            {"row_number": 5, "account_id": "Tổng"},
            {"row_number": 6, "account_id": "'3333333333'"},
            {"row_number": 7, "account_id": "2222222222"},  # trùng -> dedupe
        ]
    }
    assert extract_c4_act_ids_from_tab(tab) == ["2222222222", "3333333333"]


def test_sync_c4_cho_1_khach_va_toan_bo_khach(db):
    via = ViaProfile(
        uid="9900112233",
        profile_name="VIA C4 Test",
        profile_dir="profiles/c4",
        user_agent="UA",
        encrypted_credentials=encrypt_via_credentials({"access_token": "EAAQc4test"}),
        token_status="ACTIVE",
    )
    db.add(via)
    db.flush()

    c1 = Customer(name="C4_KHACH_1", is_active=True)
    c2 = Customer(name="C4_KHACH_2", is_active=True)
    db.add_all([c1, c2])
    db.flush()

    acc_unassigned = SyncedAdAccount(
        via_profile_id=via.id,
        act_id="1000000001",
        name="TK Chưa Gán",
        status_dot="LIVE",
        currency="USD",
    )
    acc_matched = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=c1.id,
        act_id="1000000002",
        name="TK Đã Khớp C1",
        status_dot="LIVE",
        currency="USD",
    )
    acc_conflict = SyncedAdAccount(
        via_profile_id=via.id,
        customer_id=c2.id,
        act_id="1000000003",
        name="TK Thuộc C2",
        status_dot="LIVE",
        currency="USD",
    )
    acc_for_c2 = SyncedAdAccount(
        via_profile_id=via.id,
        act_id="1000000004",
        name="TK Chưa Gán Cho C2",
        status_dot="LIVE",
        currency="USD",
    )
    db.add_all([acc_unassigned, acc_matched, acc_conflict, acc_for_c2])
    db.flush()

    src = SheetReportSource(
        period="2027-04",
        spreadsheet_id="sheet_c4_test",
        name="Báo cáo C4",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.flush()

    snap = SheetReportSnapshot(
        source_id=src.id,
        read_at=datetime.now(timezone.utc),
        mapping_version="v1",
        mapping_config={},
        quality="READY",
        report={
            "status": "READY",
            "customers": [
                {
                    "sheet_id": 11,
                    "source_sheet": "C4_KHACH_1",
                    "account_rows": [
                        {"row_number": 4, "account_id": "1000000001"},
                        {"row_number": 5, "account_id": "act_1000000002"},
                        {"row_number": 6, "account_id": "1000000003"},
                        {"row_number": 7, "account_id": "9999999999"},
                    ],
                },
                {
                    "sheet_id": 22,
                    "source_sheet": "C4_KHACH_2",
                    "account_rows": [
                        {"row_number": 4, "account_id": "1000000004"},
                    ],
                },
            ],
        },
    )
    db.add(snap)
    db.flush()
    # Mô phỏng snapshot #6 PARTIAL / 0 tab mới hơn -> sync C4:C vẫn phải fallback sang snap có dữ liệu tab
    db.add(
        SheetReportSnapshot(
            source_id=src.id,
            read_at=datetime.now(timezone.utc),
            mapping_version="v1",
            mapping_config={},
            quality="PARTIAL",
            report={"status": "PARTIAL", "customers": []},
        )
    )
    db.add_all([
        SheetReportCustomerLink(
            source_id=src.id, sheet_id=11, source_title="C4_KHACH_1", customer_id=c1.id, active=True
        ),
        SheetReportCustomerLink(
            source_id=src.id, sheet_id=22, source_title="C4_KHACH_2", customer_id=c2.id, active=True
        ),
    ])
    db.commit()

    # 1. Kiểm tra gợi ý chỉ đọc trước khi sync
    sugg = get_customer_c4_suggestions(db, c1.id, source_id=src.id)
    assert sugg["suggested_account_ids"] == ["1000000001", "1000000002"]
    assert sugg["missing_in_system"] == ["9999999999"]
    assert len(sugg["conflicts"]) == 1
    assert sugg["conflicts"][0]["current_customer_id"] == c2.id

    # 2. Đồng bộ C4:C cho riêng c1
    res_c1 = sync_customer_ad_accounts_from_sheets(db, source_id=src.id, customer_id=c1.id)
    db.commit()
    assert [x["act_id"] for x in res_c1["auto_assigned"]] == ["1000000001"]
    assert [x["act_id"] for x in res_c1["already_matched"]] == ["1000000002"]
    assert [x["act_id"] for x in res_c1["conflicts"]] == ["1000000003"]
    assert res_c1["missing_in_system"] == ["9999999999"]

    db.refresh(acc_unassigned)
    db.refresh(acc_conflict)
    assert acc_unassigned.customer_id == c1.id
    assert acc_conflict.customer_id == c2.id  # không tự ý ghi đè

    # 3. Đồng bộ toàn bộ khách hàng trên nguồn Sheet (qua API endpoint)
    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        all_res = client.post(f"/api/v1/sheets/sources/{src.id}/sync-customer-ad-accounts")
        assert all_res.status_code == 200
        body = all_res.json()
        assert body["total_customers_processed"] == 2
        assert body["total_auto_assigned"] == 1  # acc_for_c2 cho c2
        db.refresh(acc_for_c2)
        assert acc_for_c2.customer_id == c2.id
    finally:
        client.close()
        app.dependency_overrides.clear()


def test_c4_extract_with_blank_rows_multi_ids_and_decimal():
    from decimal import Decimal
    from app.services.customer_sheets import _extract_c4_ids_from_values

    values = [
        ["1111111111"],
        [],  # ô trống xen kẽ - tuyệt đối không dừng sớm
        ["act_2222222222, 3333333333\n4444444444 5555555555"],
        [""],
        [Decimal("1150000000000001")],  # không bị mất chữ số hay 1.15E+15
    ]
    assert _extract_c4_ids_from_values(values) == [
        "1111111111",
        "2222222222",
        "3333333333",
        "4444444444",
        "5555555555",
        "1150000000000001",
    ]


def test_c4_batch_get_old_snapshot_and_multi_customers_hero_messi_tommy(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.ad_account import AdAccount, AdAccountAssignment
    from app.models.customer import Customer
    from app.models.sheet_reports import (
        SheetReportCustomerLink,
        SheetReportSnapshot,
        SheetReportSource,
    )
    from app.models.via import SyncedAdAccount, ViaProfile

    via = ViaProfile(uid="600111222", profile_name="VIA C4 Batch", profile_dir="profiles/600111222", user_agent="Mozilla/5.0", encrypted_credentials="")
    db.add(via)
    db.flush()

    hero = Customer(name="HERO_TEST", public_sheet_url="https://docs.google.com/spreadsheets/d/TEAM_SHEET_ID_1234567890/edit#gid=101", is_active=True)
    messi = Customer(name="MESSI_TEST", public_sheet_url="https://docs.google.com/spreadsheets/d/TEAM_SHEET_ID_1234567890/edit#gid=102", is_active=True)
    tommy = Customer(name="TOMMY_TEST", is_active=True)
    db.add_all([hero, messi, tommy])
    db.flush()

    src = SheetReportSource(
        name="Old Snapshot Source",
        spreadsheet_id="OLD_SNAP_ID",
        period="2027-12",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.flush()

    # Snapshot cũ KHÔNG có c4_act_ids
    snap = SheetReportSnapshot(
        source_id=src.id,
        read_at=datetime.now(timezone.utc),
        mapping_version="v1",
        mapping_config={},
        quality="READY",
        report={"status": "READY", "customers": [{"sheet_id": 301, "source_sheet": "TOMMY", "account_rows": []}]},
    )
    db.add(snap)
    db.add(SheetReportCustomerLink(source_id=src.id, customer_id=tommy.id, sheet_id=301, source_title="TOMMY", active=True))

    acc_hero = SyncedAdAccount(via_profile_id=via.id, act_id="7100000001", name="Hero TK")
    acc_messi = SyncedAdAccount(via_profile_id=via.id, act_id="7200000002", name="Messi TK")
    acc_tommy = SyncedAdAccount(via_profile_id=via.id, act_id="7300000003", name="Tommy TK")
    db.add_all([acc_hero, acc_messi, acc_tommy])
    db.commit()

    class FakeConn:
        def __init__(self, spreadsheet_id, use_mock=False):
            self.spreadsheet_id = spreadsheet_id

        def list_sheets(self):
            return [
                {"sheet_id": 101, "title": "HERO", "hidden": False},
                {"sheet_id": 102, "title": "MESSI", "hidden": False},
            ]

        def batch_get_values(self, ranges, value_render_option="UNFORMATTED_VALUE"):
            if self.spreadsheet_id == "TEAM_SHEET_ID_1234567890":
                return {
                    "'HERO'!C4:C": [["act_7100000001"], [], ["9999999999"]],
                    "'MESSI'!C4:C": [["7200000002"]],
                }
            if self.spreadsheet_id == "OLD_SNAP_ID":
                return {"'TOMMY'!C4:C": [[], ["7300000003"]]}
            return {}

    monkeypatch.setattr("app.connectors.sheets.GoogleSheetsConnector", FakeConn)

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app)
        res = client.post("/api/v1/adscheck/sync-c4-customers")
        assert res.status_code == 200
        body = res.json()
        assert body["total_c4_ids_found"] >= 4
        assert body["total_auto_assigned"] >= 3
        db.refresh(acc_hero)
        db.refresh(acc_messi)
        db.refresh(acc_tommy)
        assert acc_hero.customer_id == hero.id
        assert acc_messi.customer_id == messi.id
        assert acc_tommy.customer_id == tommy.id

        # Kiểm tra AdAccountAssignment cũng được tạo
        ad_hero = db.query(AdAccount).filter(AdAccount.meta_ad_account_id == "act_7100000001").one()
        asg = db.query(AdAccountAssignment).filter(AdAccountAssignment.ad_account_id == ad_hero.id, AdAccountAssignment.customer_id == hero.id).one()
        assert asg.valid_to is None
        client.close()
    finally:
        app.dependency_overrides.clear()


def test_sync_internal_sheet_links_skips_hidden_and_never_leaks_to_telegram_balance(db, monkeypatch, admin_headers):
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    from app.models.customer import Customer
    from app.models.sheet_reports import SheetReportSource
    from app.services.telegram_bot import TelegramBotAgent

    hunter = Customer(
        name="HUNTER_INT_TEST",
        public_sheet_url="https://docs.google.com/spreadsheets/d/PUBLIC_TEAM_SHEET_123456/edit#gid=111",
        is_active=True,
    )
    db.add(hunter)
    db.flush()

    src = SheetReportSource(
        name="Nội bộ T12",
        spreadsheet_id="INTERNAL_SHEET_1234567890",
        period="2028-12",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.commit()

    class FakeInternalConn:
        def __init__(self, spreadsheet_id, use_mock=False):
            self.spreadsheet_id = spreadsheet_id

        def list_sheets(self):
            return [
                {"sheet_id": 777, "title": "HUNTER_INT_TEST T12", "hidden": True},
                {"sheet_id": 888, "title": "HUNTER_INT_TEST T12", "hidden": False},
            ]

    monkeypatch.setattr("app.connectors.sheets.GoogleSheetsConnector", FakeInternalConn)

    app.dependency_overrides[get_db] = lambda: db
    try:
        client = TestClient(app, headers=admin_headers)
        res = client.post("/api/v1/customers/sync-internal-sheet-links")
        assert res.status_code == 200
        body = res.json()
        assert body["hidden_tabs_skipped"] == 1
        assert body["matched_count"] >= 1

        db.refresh(hunter)
        expected_url = "https://docs.google.com/spreadsheets/d/INTERNAL_SHEET_1234567890/edit#gid=888"
        assert hunter.internal_sheet_url == expected_url
        assert hunter.internal_sheet_tab_name == "HUNTER_INT_TEST T12"

        # Kiểm tra GET /api/v1/customers trả về đủ internal_sheet_url & public_sheet_url
        list_res = client.get("/api/v1/customers")
        assert list_res.status_code == 200
        hunter_row = next(x for x in list_res.json() if x["id"] == hunter.id)
        assert hunter_row["internal_sheet_url"] == expected_url
        assert hunter_row["internal_sheet_tab_name"] == "HUNTER_INT_TEST T12"
        assert hunter_row["public_sheet_url"] == hunter.public_sheet_url

        # Kiểm tra Bot Telegram /balance KHÔNG BAO GIỜ lộ internal_sheet_url
        monkeypatch.setattr(
            "app.services.customer_sheets.read_customer_direct_sheet_tab",
            lambda cust, **kwargs: {
                "tab": {
                    "period_totals": {"current_balance": {"value": "1000000"}},
                    "closing_balances": {},
                },
                "public_sheet_url": cust.public_sheet_url,
            },
        )
        bot = TelegramBotAgent.__new__(TelegramBotAgent)
        reply_text = bot._customer_balance_text(db, hunter)
        assert "INTERNAL_SHEET_1234567890" not in reply_text
        assert "#gid=888" not in reply_text
        assert "PUBLIC_TEAM_SHEET_123456" in reply_text
        client.close()
    finally:
        app.dependency_overrides.clear()
