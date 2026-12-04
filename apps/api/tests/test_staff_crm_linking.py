"""Hồi quy liên kết tài khoản login và hồ sơ CRM."""
from __future__ import annotations

from app.core.security import resolve_staff_scope
from app.models.staff import StaffCustomerAssignment, StaffMember
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401  (fixture dùng chung)


def _admin(w):
    w.staff.role = "ADMIN"
    w.db.commit()
    return headers(w.staff)


def _login(w, name, customer_ids):
    from app.models.staff import StaffUser, hash_password

    user = StaffUser(username=name, full_name=name, password_hash=hash_password("Passw0rd!x"),
                     role="STAFF_OPS", is_active=True, assigned_customer_ids=customer_ids, team_ids=[])
    w.db.add(user)
    w.db.commit()
    return user


def _member(w, name, customer_ids=()):
    member = StaffMember(name=name, status="ACTIVE")
    w.db.add(member)
    w.db.flush()
    w.db.add_all([StaffCustomerAssignment(staff_id=member.id, customer_id=cid) for cid in customer_ids])
    w.db.commit()
    return member


def _scope(w, user):
    w.db.expire_all()
    return resolve_staff_scope(w.db, user)["customer_ids"]


def test_patch_crm_link_copies_login_grants_into_empty_profile(workspace):  # noqa: F811
    w = workspace
    admin = _admin(w)
    user = _login(w, "copy-me", [w.customers[0].id])
    member = _member(w, "Empty")
    response = w.client.patch(f"/api/v1/staff-crm/{member.id}", headers=admin, json={"user_id": user.id})
    assert response.status_code == 200, response.text
    assert _scope(w, user) == [w.customers[0].id]


def test_patch_crm_link_keeps_crm_authoritative(workspace):  # noqa: F811
    w = workspace
    admin = _admin(w)
    user = _login(w, "crm-wins", [w.customers[0].id])
    member = _member(w, "Has grants", [w.customers[1].id])
    assert w.client.patch(f"/api/v1/staff-crm/{member.id}", headers=admin, json={"user_id": user.id}).status_code == 200
    assert _scope(w, user) == [w.customers[1].id]


def test_patch_crm_link_rejects_deleted_customer_id_without_side_effects(workspace):  # noqa: F811
    w = workspace
    admin = _admin(w)
    user = _login(w, "stale-ids", [999999])
    member = _member(w, "Stale")
    response = w.client.patch(f"/api/v1/staff-crm/{member.id}", headers=admin, json={"user_id": user.id})
    assert response.status_code == 422 and "999999" in response.text
    w.db.expire_all()
    assert member.user_id is None and user.assigned_customer_ids == [999999]


def test_patch_account_switches_and_unlinks_crm_profile(workspace):  # noqa: F811
    w = workspace
    admin = _admin(w)
    user = _login(w, "switcher", [])
    first = _member(w, "First", [w.customers[0].id])
    second = _member(w, "Second", [w.customers[1].id])
    url = f"/api/v1/staff/{user.id}"

    assert w.client.patch(url, headers=admin, json={"crm_staff_id": first.id}).status_code == 200
    assert _scope(w, user) == [w.customers[0].id]
    switched = w.client.patch(url, headers=admin, json={"crm_staff_id": second.id})
    assert switched.status_code == 200, switched.text
    assert _scope(w, user) == [w.customers[1].id] and first.user_id is None and second.user_id == user.id
    # Không gửi crm_staff_id = giữ liên kết.
    assert w.client.patch(url, headers=admin, json={"email": "a@example.test"}).json()["crm_staff_id"] == second.id

    unlinked = w.client.patch(url, headers=admin, json={"crm_staff_id": None})
    assert unlinked.status_code == 200 and unlinked.json()["crm_staff_id"] is None
    assert _scope(w, user) == [] and second.user_id is None


def test_switch_to_profile_owned_by_other_account_is_rejected_and_rolled_back(workspace):  # noqa: F811
    w = workspace
    admin = _admin(w)
    owner, mover = _login(w, "owner-acc", []), _login(w, "mover-acc", [])
    taken, mine = _member(w, "Taken"), _member(w, "Mine")
    assert w.client.patch(f"/api/v1/staff/{owner.id}", headers=admin, json={"crm_staff_id": taken.id}).status_code == 200
    assert w.client.patch(f"/api/v1/staff/{mover.id}", headers=admin, json={"crm_staff_id": mine.id}).status_code == 200
    response = w.client.patch(f"/api/v1/staff/{mover.id}", headers=admin, json={"crm_staff_id": taken.id})
    assert response.status_code == 409
    w.db.expire_all()
    assert mine.user_id == mover.id and taken.user_id == owner.id


def test_staff_detail_reports_team_and_company_without_widening_scope(workspace):  # noqa: F811
    w = workspace
    admin = _admin(w)
    team = w.teams[0]
    team.company_name = "Cong Ty Demo"
    mine, loner = w.customers[0], w.customers[1]
    mine.team_id, loner.team_id = team.id, None
    member = _member(w, "Detail")
    w.db.commit()
    response = w.client.put(f"/api/v1/staff-crm/{member.id}/customers", headers=admin, json={"assignments": [
        {"customer_id": mine.id, "commission_rate": "0"}, {"customer_id": loner.id, "commission_rate": "0"}]})
    assert response.status_code == 200, response.text
    detail = w.client.get(f"/api/v1/staff-crm/{member.id}", headers=admin).json()
    rows = {row["customer_id"]: row for row in detail["customers"]}
    assert (rows[mine.id]["team_name"], rows[mine.id]["company_name"]) == (team.name, "Cong Ty Demo")
    assert (rows[loner.id]["team_name"], rows[loner.id]["company_name"]) == (None, None)
    assert detail["customer_teams"] == [{"team_id": team.id, "team_name": team.name, "company_name": "Cong Ty Demo"}]
    assert detail["team_assignments"] == []  # chỉ hiển thị, không tạo phân công Team
