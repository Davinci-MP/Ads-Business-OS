from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.security import resolve_staff_scope
from app.models.base import Base
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser
from app.models.team import StaffTeamAssignment
from app.services import staff_crm
from test_staff_dashboard_rbac import headers, workspace


def crm_member(w):
    member = StaffMember(name="NV TEST", status="ACTIVE")
    w.db.add(member); w.db.flush()
    customer = StaffCustomerAssignment(staff_id=member.id, customer_id=w.customers[0].id,
        acquisition_type="STAFF_BROUGHT", commission_basis="ON_SPEND", commission_rate=Decimal("0.25"),
        effective_from=date(2026, 11, 1), note="Giữ cấu hình đã duyệt")
    team = StaffTeamAssignment(staff_id=member.id, team_id=w.teams[1].id, manage_full_team=True,
                               commission_rate=Decimal("0.30"), commission_basis="ON_SERVICE_FEE")
    w.db.add_all([customer, team]); w.db.commit()
    return member, customer, team


def create_account(w, **overrides):
    return w.client.post("/api/v1/staff", headers=headers(w.owner), json={
        "username": "new_login", "full_name": "Tên nhập khác", "password": "LinkFixture!9", "role": "STAFF_OPS",
        **overrides,
    })


def test_grant_existing_crm_inherits_scope_without_duplicate_or_commission_changes(workspace):
    w = workspace
    member, customer, team = crm_member(w)
    income = staff_crm.get_staff_detail(w.db, member.id, month="2026-11")["income"]
    count = w.db.query(StaffMember).count()
    response = create_account(w, crm_staff_id=member.id)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["crm_staff_id"] == member.id and result["full_name"] == member.name
    assert result["assigned_customer_ids"] == [w.customers[0].id]
    assert result["team_ids"] == [w.teams[1].id]
    assert w.db.query(StaffMember).count() == count
    assert member.user_id == result["id"]
    assert resolve_staff_scope(w.db, w.db.get(StaffUser, result["id"]))["customer_ids"] == [c.id for c in w.customers]
    assert staff_crm.get_staff_detail(w.db, member.id, month="2026-11")["income"] == income
    assert customer.commission_rate == Decimal("0.25") and team.commission_rate == Decimal("0.30")
    assert w.db.query(StaffCustomerAssignment).filter_by(staff_id=member.id).count() == 1
    assert "password_hash" not in result


def test_existing_login_can_link_crm_without_creating_any_record(workspace):
    w = workspace
    member, _, _ = crm_member(w)
    users, members = w.db.query(StaffUser).count(), w.db.query(StaffMember).count()
    response = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={"crm_staff_id": member.id})
    assert response.status_code == 200, response.text
    assert w.db.query(StaffUser).count() == users and w.db.query(StaffMember).count() == members
    assert member.user_id == w.staff.id and w.staff.full_name == member.name
    assert w.staff.team_ids == [w.teams[1].id]


def test_duplicate_links_and_missing_crm_roll_back_account_creation(workspace):
    w = workspace
    member, _, _ = crm_member(w)
    first = create_account(w, crm_staff_id=member.id)
    assert first.status_code == 201
    users, members = w.db.query(StaffUser).count(), w.db.query(StaffMember).count()
    duplicate = create_account(w, username="duplicate_login", crm_staff_id=member.id)
    assert duplicate.status_code == 409, duplicate.text
    missing = create_account(w, username="missing_crm", crm_staff_id=9999)
    assert missing.status_code == 404
    assert w.db.query(StaffUser).count() == users
    assert w.db.get(StaffMember, member.id).user_id == first.json()["id"]
    duplicate_crm = w.client.post("/api/v1/staff-crm", headers=headers(w.owner), json={"name": "Trùng", "user_id": first.json()["id"]})
    assert duplicate_crm.status_code == 409, duplicate_crm.text
    assert w.db.query(StaffMember).count() == members


def test_permission_edits_sync_both_directions_and_keep_assignment_history(workspace):
    w = workspace
    member, customer, team = crm_member(w)
    response = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={"crm_staff_id": member.id})
    assert response.status_code == 200
    response = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={"assigned_customer_ids": [], "team_ids": []})
    assert response.status_code == 200, response.text
    assert not customer.is_active and not team.is_active
    assert customer.commission_rate == Decimal("0.25") and customer.note == "Giữ cấu hình đã duyệt"
    assert customer.effective_from == date(2026, 11, 1)
    w.staff.assigned_customer_ids = [w.customers[0].id]; w.staff.team_ids = [w.teams[1].id]; w.db.commit()
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == []
    response = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={
        "assigned_customer_ids": [w.customers[0].id], "team_ids": [w.teams[1].id], "full_name": "Tên mới",
    })
    assert response.status_code == 200 and customer.is_active and team.is_active
    assert team.commission_rate == Decimal("0.30") and member.name == "Tên mới"
    response = w.client.put(f"/api/v1/staff-crm/{member.id}/customers", headers=headers(w.owner), json={"assignments": [{"customer_id": w.customers[1].id}]})
    assert response.status_code == 200, response.text
    assert w.staff.assigned_customer_ids == [w.customers[1].id]
    response = w.client.put(f"/api/v1/staff-crm/{member.id}/teams", headers=headers(w.owner), json={"team_assignments": []})
    assert response.status_code == 200 and w.staff.team_ids == []
    response = w.client.delete(f"/api/v1/staff-crm/{member.id}/customers/{w.customers[1].id}", headers=headers(w.owner))
    assert response.status_code == 200 and w.staff.assigned_customer_ids == []
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == []


def test_new_person_creates_exactly_one_linked_crm_profile(workspace):
    w = workspace
    count = w.db.query(StaffMember).count()
    response = create_account(w, create_crm_profile=True, assigned_customer_ids=[w.customers[0].id])
    assert response.status_code == 201, response.text
    member = w.db.get(StaffMember, response.json()["crm_staff_id"])
    assert member.user_id == response.json()["id"] and member.name == "Tên nhập khác"
    assert w.db.query(StaffMember).count() == count + 1
    assert [p for p in staff_crm.staff_access_profiles(w.db) if p["id"] == member.id][0]["assigned_customer_ids"] == [w.customers[0].id]


def test_linked_profile_name_status_and_non_full_team_membership(workspace):
    w = workspace
    member, customer, team = crm_member(w)
    team.manage_full_team = False; w.db.commit()
    response = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={"crm_staff_id": member.id})
    assert response.status_code == 200 and w.staff.team_ids == []
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == [w.customers[0].id]
    response = w.client.patch(f"/api/v1/staff-crm/{member.id}", headers=headers(w.owner), json={"name": "Lê Trần Khánh Tùng", "status": "INACTIVE"})
    assert response.status_code == 200 and w.staff.full_name == "Lê Trần Khánh Tùng"
    assert w.staff.assigned_customer_ids == [] and resolve_staff_scope(w.db, w.staff)["customer_ids"] == []
    assert customer.is_active and team.is_active and not team.manage_full_team
    response = w.client.get("/api/v1/staff-crm/access-profiles", headers=headers(w.owner))
    assert response.status_code == 200 and "password_hash" not in response.text and "base_salary" not in response.text
    assert w.client.get("/api/v1/staff-crm/access-profiles", headers=headers(w.staff)).status_code == 403


def test_editing_linked_account_preserves_session_revocation_with_autoflush_disabled(workspace):
    w = workspace
    member, _, _ = crm_member(w)
    assert w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={"crm_staff_id": member.id}).status_code == 200
    old_headers = headers(w.staff)
    old_version = w.staff.token_version
    w.db.autoflush = False  # SessionLocal uses this in the running application.
    response = w.client.patch(f"/api/v1/staff/{w.staff.id}", headers=headers(w.owner), json={
        "crm_staff_id": member.id, "password": "UpdatedLinkFixture!9", "assigned_customer_ids": [], "team_ids": [],
    })
    assert response.status_code == 200, response.text
    assert response.json()["token_version"] == old_version + 1
    assert w.client.get("/api/v1/auth/me", headers=old_headers).status_code == 401
    assert resolve_staff_scope(w.db, w.staff)["customer_ids"] == []


@pytest.mark.parametrize("collision", ["same_member", "same_account"])
def test_concurrent_link_claim_cannot_create_duplicate_associations(tmp_path, collision):
    engine = create_engine(f"sqlite:///{tmp_path / 'links.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([StaffUser(id=i, username=f"login{i}", role="STAFF_OPS", password_hash="fixture") for i in (1, 2)])
        db.add_all([StaffMember(id=i, name=f"Member {i}") for i in (1, 2)]); db.commit()
    barrier = Barrier(2)
    def link(index):
        with Session(engine) as db:
            user = db.get(StaffUser, 1 if collision == "same_account" else index)
            member = db.get(StaffMember, 1 if collision == "same_member" else index)
            barrier.wait(timeout=10)
            try:
                staff_crm.bind_login_account(db, member, user); db.commit()
                return "linked"
            except ValueError:
                db.rollback()
                return "rejected"
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(link, (1, 2))) == ["linked", "rejected"]
        with Session(engine) as db:
            assert db.query(StaffMember).filter(StaffMember.user_id.is_not(None)).count() == 1
    finally:
        engine.dispose()
