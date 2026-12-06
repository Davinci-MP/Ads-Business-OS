"""Exercise the real app boundary with signed staff sessions and isolated data."""
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.security import create_access_token, resolve_staff_scope
from app.db import get_db
from app.main import app
from app.models import AdAccount, AdAccountAssignment, Campaign, Customer, SyncedAdAccount, SyncedBM, ViaProfile
from app.models.base import Base
from app.models.campaign import RECOGNITION_CONFIRMED
from app.models.spend import SpendSnapshot
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser, hash_password
from app.models.team import StaffTeamAssignment, Team
from app.services import dashboard


@pytest.fixture
def workspace(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings, "staff_auth_secret", "staff-rbac-fixture-signing-key")
    monkeypatch.setattr(dashboard, "build_job_connector", lambda db: SimpleNamespace(mode="mock"))
    with Session(engine, expire_on_commit=False) as db:
        teams = [Team(name=f"Team {i}") for i in range(2)]
        db.add_all(teams); db.flush()
        customers = [Customer(name=f"Customer {i}", team_id=teams[i].id) for i in range(2)]
        db.add_all(customers); db.flush()
        owner = StaffUser(username="owner", full_name="Owner", role="OWNER", password_hash=hash_password("OwnerFixture!9"), is_active=True)
        staff = StaffUser(username="staff", full_name="Staff", role="STAFF_OPS", password_hash=hash_password("StaffFixture!9"), is_active=True,
                          assigned_customer_ids=[customers[0].id], permissions=["can_share_bm", "can_revoke_bm", "can_view_finance"])
        via = ViaProfile(uid="fixture-via", profile_name="Fixture", profile_dir="fixture", user_agent="pytest", encrypted_credentials="encrypted-fixture", token_status="ACTIVE")
        db.add_all([owner, staff, via]); db.flush()
        accounts = []
        for i, customer in enumerate(customers):
            act = f"123456789{i}"
            account = AdAccount(meta_ad_account_id=f"act_{act}", name=f"Account {i}", timezone_name="Asia/Ho_Chi_Minh")
            synced = SyncedAdAccount(act_id=act, via_profile_id=via.id, customer_id=customer.id, bm_id=f"900{i}",
                                     name=account.name, currency="USD", account_status=1, status_dot="LIVE", balance=Decimal(10 + i))
            db.add_all([account, synced, SyncedBM(bm_id=f"900{i}", name=f"BM {i}", via_profile_id=via.id, is_primary_rental=True)])
            db.flush()
            db.add(AdAccountAssignment(ad_account_id=account.id, customer_id=customer.id, valid_from=datetime(2026, 1, 1, tzinfo=timezone.utc)))
            campaign = Campaign(meta_campaign_id=f"campaign-{i}", name=f"Campaign {i}", customer_id=customer.id, ad_account_id=account.id,
                                recognition_status=RECOGNITION_CONFIRMED, report_period_end=date(2026, 11, 25))
            db.add(campaign); db.flush()
            db.add(SpendSnapshot(campaign_id=campaign.id, snapshot_at=datetime(2026, 11, 25, 10, tzinfo=timezone.utc),
                                 spend_amount=Decimal(100 * (i + 1)), currency="USD", data_status="VERIFIED"))
            accounts.append(synced)
        db.commit()
        previous = dict(app.dependency_overrides)
        app.dependency_overrides[get_db] = lambda: db
        try:
            yield SimpleNamespace(db=db, client=TestClient(app), staff=staff, owner=owner, customers=customers, teams=teams, accounts=accounts)
        finally:
            app.dependency_overrides.clear(); app.dependency_overrides.update(previous)
    engine.dispose()


def headers(user):
    return {"Authorization": f"Bearer {create_access_token(user.id, token_version=user.token_version)}"}


def test_dashboard_scope_cannot_read_admin_frozen_cache_or_treasury(workspace, monkeypatch):
    w = workspace
    monkeypatch.setattr(dashboard.treasury_service, "get_treasury_summary", lambda db: {
        "breakdown": {"binance": {"total_usdt": "999999", "accounts_count": 1}, "pingpong": {"total_usd": "888888", "accounts_count": 1}},
    })
    path = "/api/v1/dashboard/operational?date_from=2026-11-25&date_to=2026-11-25"
    admin = w.client.get(path, headers=headers(w.owner))
    assert admin.status_code == 200, admin.text
    assert admin.json()["metrics"]["assigned_accounts"] == 2
    monkeypatch.setattr(dashboard.treasury_service, "get_treasury_summary", lambda db: pytest.fail("Staff must not load global treasury"))
    result = w.client.get(path, headers=headers(w.staff))
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload["metrics"]["assigned_accounts"] == 1
    assert Decimal(payload["metrics"]["today_spend_by_currency"]["USD"]) == Decimal("100")
    assert {r["customer_id"] for r in payload["spend_breakdown_accounts"]} == {w.customers[0].id}
    assert "Customer 1" not in result.text and "999999" not in result.text
    assert "encrypted-fixture" not in result.text and "access_token" not in result.text
    assert payload["frozen_cache"] is False


def test_reference_lists_and_empty_scope(workspace):
    w = workspace
    assert [c["id"] for c in w.client.get("/api/v1/customers", headers=headers(w.staff)).json()] == [w.customers[0].id]
    assert [bm["bm_id"] for bm in w.client.get("/api/v1/ad-accounts/share-bm/bms", headers=headers(w.staff)).json()] == ["9000"]
    w.staff.assigned_customer_ids = []; w.db.commit()
    assert w.client.get("/api/v1/customers", headers=headers(w.staff)).json() == []
    overview = w.client.get("/api/v1/dashboard/overview", headers=headers(w.staff))
    assert overview.status_code == 200
    assert overview.json()["totals"]["customers"] == 0
    assert overview.json()["last_sync_at"] is None


def test_team_grants_and_inactive_crm_assignments(workspace):
    w = workspace
    w.staff.assigned_customer_ids = []
    member = StaffMember(name="Linked", user_id=w.staff.id, status="ACTIVE")
    w.db.add(member); w.db.flush()
    grant = StaffTeamAssignment(staff_id=member.id, team_id=w.teams[1].id, is_active=True, manage_full_team=False)
    customer_grant = StaffCustomerAssignment(staff_id=member.id, customer_id=w.customers[0].id, is_active=False)
    w.db.add_all([grant, customer_grant]); w.db.commit()
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == []
    customer_grant.is_active = True; w.db.commit()
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == [w.customers[0].id]
    grant.manage_full_team = True; w.db.commit()
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == [w.customers[0].id, w.customers[1].id]
    member.status = "INACTIVE"; w.db.commit()
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == []
    w.staff.team_ids = [w.teams[0].id]; w.db.commit()
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == []
    member.user_id = None; w.db.commit()
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == [w.customers[0].id]


def test_customers_page_staff_sees_only_scope_and_admin_actions_are_forbidden(workspace):
    """Trang /customers cho Staff: GET danh sách + /dashboard/accounts chỉ trong phạm vi được giao;
    mọi thao tác quản trị (tạo/xóa/sửa khách, đối soát tháng, định tuyến BM, tổng tài chính) đều 403."""
    w = workspace
    staff_h, owner_h = headers(w.staff), headers(w.owner)

    # Đọc danh sách: Staff chỉ thấy khách được giao; Admin thấy cả hai.
    staff_customers = w.client.get("/api/v1/customers", headers=staff_h)
    assert staff_customers.status_code == 200, staff_customers.text
    assert [c["id"] for c in staff_customers.json()] == [w.customers[0].id]
    assert "Customer 1" not in staff_customers.text  # không lộ khách ngoài phạm vi
    assert {c["id"] for c in w.client.get("/api/v1/customers", headers=owner_h).json()} >= {
        w.customers[0].id, w.customers[1].id
    }

    # KPI "TKQC đã gán" tính từ /dashboard/accounts: Staff chỉ đếm 1 TKQC thuộc phạm vi, Admin thấy cả 2.
    staff_accounts = w.client.get("/api/v1/dashboard/accounts", headers=staff_h)
    assert staff_accounts.status_code == 200, staff_accounts.text
    assert [row["customer_id"] for row in staff_accounts.json()] == [w.customers[0].id]
    assert len(w.client.get("/api/v1/dashboard/accounts", headers=owner_h).json()) == 2

    # Bộ lọc telegram_linked kết hợp đúng với phạm vi Staff (khách được giao chưa có chat_id).
    unlinked = w.client.get("/api/v1/customers", headers=staff_h, params={"telegram_linked": "false"})
    assert [c["id"] for c in unlinked.json()] == [w.customers[0].id]
    assert w.client.get("/api/v1/customers", headers=staff_h, params={"telegram_linked": "true"}).json() == []

    # Thao tác quản trị trên /customers đều 403 với Staff (kể cả khách TRONG phạm vi).
    in_scope, out_scope = w.customers[0].id, w.customers[1].id
    admin_only = [
        ("POST", "/customers", {"name": "Khách Staff Không Được Tạo"}),
        ("DELETE", f"/customers/{in_scope}", None),
        ("PATCH", f"/customers/{in_scope}", {"name": "Đổi tên", "fee_rate": "0.05"}),
        ("PATCH", f"/customers/{out_scope}", {"name": "Ngoài phạm vi", "fee_rate": "0.05"}),
        ("POST", "/customers/reconcile-month", {"month": "2026-11"}),
        ("POST", "/customers/sync-internal-sheet-links", {}),
        ("PUT", f"/customers/{in_scope}/ad-accounts", {"act_ids": []}),
        ("GET", "/customers/bm-options", None),            # Định tuyến BM
        ("GET", "/sheets/sources/year-summary", None),     # Tổng tài chính
    ]
    for method, path, body in admin_only:
        resp = w.client.request(method, f"/api/v1{path}", headers=staff_h, json=body)
        assert resp.status_code == 403, f"{method} {path} -> {resp.status_code}: {resp.text}"

    # Khách TRONG phạm vi vẫn còn nguyên (không bị Staff xóa/sửa).
    w.db.refresh(w.customers[0])
    assert w.customers[0].is_active is True
    assert w.customers[0].name == "Customer 0"


def test_account_history_does_not_reveal_other_customers(workspace):
    w = workspace
    account = w.db.query(AdAccount).filter_by(meta_ad_account_id="act_1234567890").one()
    w.db.add(AdAccountAssignment(ad_account_id=account.id, customer_id=w.customers[1].id,
                                valid_from=datetime(2025, 1, 1, tzinfo=timezone.utc), valid_to=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    w.db.commit()
    response = w.client.get("/api/v1/dashboard/accounts", headers=headers(w.staff))
    assert response.status_code == 200, response.text
    assert len(response.json()) == 1
    assert "Customer 1" not in response.text
    assert response.json()[0]["purchase_cost"] is None


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/staff", None), ("GET", "/staff/audit-logs", None), ("GET", "/staff-crm", None),
    ("GET", "/vias", None), ("GET", "/teams", None), ("GET", "/dashboard/system", None),
    ("GET", "/dashboard/treasury-summary", None), ("GET", "/dashboard/campaigns", None),
    ("GET", "/reports/daily", None), ("POST", "/dashboard/refresh-live-spend", {}),
    ("PUT", "/customers/monthly-fee/bulk", {"customer_ids": [2], "month": "2026-11", "fee_rate": 0.1}),
])
def test_staff_is_forbidden_from_global_admin_apis(workspace, method, path, body):
    response = workspace.client.request(method, f"/api/v1{path}", headers=headers(workspace.staff), json=body)
    assert response.status_code == 403, response.text


@pytest.mark.parametrize("override", [
    {"customer_id": 2}, {"ad_account_id": "1234567891"}, {"ad_account_id": "9999999999"},
    {"business_id": "9001"}, {"tasks": ["MANAGE"]},
])
def test_share_rejects_forged_customer_account_or_bm(workspace, monkeypatch, override):
    from app.api.v1 import bm_shares
    w = workspace
    monkeypatch.setattr(bm_shares.service, "create", lambda *args: pytest.fail("Out-of-scope share reached Meta workflow"))
    body = {"customer_id": w.customers[0].id, "ad_account_id": w.accounts[0].act_id, "business_id": "9000",
            "share_mode": "email", "target_value": "recipient@example.test"}
    response = w.client.post("/api/v1/ad-accounts/share-bm", headers=headers(w.staff), json={**body, **override})
    assert response.status_code == 403, response.text


def test_staff_management_permissions_and_session_revocation(workspace):
    w = workspace
    old_headers = headers(w.staff)
    result = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={
        "role": "staff", "team_ids": [w.teams[1].id], "assigned_customer_ids": [], "permissions": ["can_revoke_bm"],
    })
    assert result.status_code == 200, result.text
    assert result.json()["permissions"] == ["can_revoke_bm"]
    assert "password_hash" not in result.text
    denied = w.client.post("/api/v1/ad-accounts/share-bm", headers=old_headers, json={
        "customer_id": w.customers[1].id, "ad_account_id": "1234567891", "business_id": "9001",
        "share_mode": "email", "target_value": "recipient@example.test",
    })
    assert denied.status_code == 403
    reset = w.client.post(f"/api/v1/staff/{w.staff.id}/reset-password", headers=headers(w.owner), json={"new_password": "ReplacementFixture!9"})
    assert reset.status_code == 200, reset.text
    assert w.client.get("/api/v1/auth/me", headers=old_headers).status_code == 401
    assert w.client.post("/api/v1/auth/login", json={"username": "staff", "password": "StaffFixture!9"}).status_code == 401
    assert w.client.post("/api/v1/auth/login", json={"username": "staff", "password": "ReplacementFixture!9"}).status_code == 200
    locked = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={"is_active": False})
    assert locked.status_code == 200
    assert w.client.get("/api/v1/auth/me", headers=headers(w.staff)).status_code == 401
    assert w.client.patch(f"/api/v1/staff/{w.owner.id}", headers=headers(w.owner), json={"is_active": False}).status_code == 409


def test_invalid_scope_or_permission_is_rejected(workspace):
    w = workspace
    for body in ({"team_ids": [999]}, {"assigned_customer_ids": [999]}, {"permissions": ["superuser"]}):
        response = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json=body)
        assert response.status_code == 422, response.text


def test_copilot_reuses_team_scope_and_blocks_global_tools(workspace, monkeypatch):
    from app.api.v1.copilot import AIOrchestrator
    from app.services.ai.tools.base import ToolContext
    from app.services.ai.tools.staff_tools import staff_get_recent_activity_logs, staff_get_vias_status
    w = workspace
    calls = []
    def process_chat(self, **kwargs):
        calls.append(kwargs["allowed_customer_ids"])
        return {"reply": "Scoped fixture", "tools_used": []}
    monkeypatch.setattr(AIOrchestrator, "process_chat", process_chat)
    w.staff.assigned_customer_ids = None; w.staff.team_ids = [w.teams[1].id]; w.db.commit()
    assert w.client.post("/api/v1/copilot/chat", headers=headers(w.staff), json={"message": "Overview"}).status_code == 200
    assert calls[-1] == [w.customers[1].id]
    w.staff.team_ids = []; w.db.commit()
    assert w.client.post("/api/v1/copilot/chat", headers=headers(w.staff), json={"message": "Overview"}).status_code == 200
    assert calls[-1] == []
    context = ToolContext(role="staff", allowed_customer_ids=[w.customers[0].id])
    assert staff_get_vias_status(w.db, context)["status"] == "forbidden"
    assert staff_get_recent_activity_logs(w.db, context)["status"] == "forbidden"


def test_audit_log_download_keeps_admin_access_and_recorded_history(workspace):
    from app.core.security import log_staff_action
    from app.models.staff import StaffAuditLog
    w = workspace
    entry = log_staff_action(w.db, w.staff, "STAFF_CRUD", target_bm_id="9000",
                             target_account_ids=["1234567890"], detail='Đã sửa "Nhân viên", giữ lịch sử')
    w.db.commit()
    count = w.db.query(StaffAuditLog).count()
    for role in ("OWNER", "ADMIN"):
        w.owner.role = role; w.db.commit()
        response = w.client.get(f"/api/v1/staff/audit-logs?staff_id={w.staff.id}", headers=headers(w.owner))
        assert response.status_code == 200, response.text
        row = next(item for item in response.json() if item["id"] == entry.id)
        assert row["username"] == w.staff.username
        assert row["role"] == "STAFF_OPS"
        assert row["detail"] == entry.detail
        assert row["target_account_ids"] == ["1234567890"]
        assert row["created_at"]
    assert w.client.get("/api/v1/staff/audit-logs", headers=headers(w.staff)).status_code == 403
    assert w.db.query(StaffAuditLog).count() == count
