from __future__ import annotations

from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.models.customer import Customer
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.spend_reconciliation import (
    backup_customer_spend_to_internal_sheet,
    reconcile_customer_sheet_vs_meta,
)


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
    assert "act_8800112233" in dry_item["cell_note"]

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
    assert "act_8800112233" in written_calls[0]["note_cell"]["note"]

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
