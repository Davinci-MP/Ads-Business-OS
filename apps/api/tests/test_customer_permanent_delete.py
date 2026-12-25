"""D-129: xóa vĩnh viễn khách rác, chặn khi còn dữ liệu quan trọng, khôi phục khách đã vô hiệu hóa."""
import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import insert, select

from app.models import Approval, AuditLog, Customer
from app.models.base import Base
from app.models.staff import StaffCustomerAssignment, StaffMember
from app.models.types import UTCDateTime
from app.models.telegram import TelegramBotConfig, TelegramMessage, TopupSubmission
from app.services import app_settings, customer_deletion as cd, spend_reconciliation as recon
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401 — fixture dùng lại

T = Base.metadata.tables


@pytest.fixture
def junk(workspace):
    w = workspace
    customer = Customer(name="test2", is_active=False, telegram_chat_id="555", portal_token="PORTAL-SECRET",
                        sheet_url="https://docs.google.com/spreadsheets/d/SECRET-SHEET")
    w.db.add(customer)
    w.db.commit()
    w.junk = customer
    return w


def purge(w, user=None, customer=None, reason="Khách tạo thử"):
    return w.client.delete(f"/api/v1/customers/{(customer or w.junk).id}", headers=headers(user or w.owner),
                           params={"permanent": "true", "reason": reason})


def _filler(column):
    if isinstance(column.type, UTCDateTime):
        return datetime(2026, 12, 1, tzinfo=timezone.utc)
    kind = column.type.python_type
    return {date: date(2026, 12, 1), Decimal: Decimal("1"), int: 1, bool: True, float: 1.0,
            dict: {}, list: []}.get(kind, f"x-{column.name}"[:8])


def add_row(w, table, **values):
    for column in table.columns:
        if column.name not in values and not column.nullable and not column.primary_key \
                and column.default is None and column.server_default is None:
            values[column.name] = _filler(column)
    w.db.execute(insert(table).values(**values))
    w.db.commit()


def test_every_customer_foreign_key_is_classified_exactly_once():
    groups = [set(cd.BLOCKING), set(cd.BLOCKING_WHILE_LIVE), cd.OWNED, cd.DETACHED]
    actual = {(table.name, column) for table, column in cd.customer_references()}
    assert set().union(*groups) == actual
    assert sum(map(len, groups)) == len(actual)


def test_admin_permanently_deletes_junk_customer_and_audit_has_no_secret(junk):
    w, cid = junk, junk.junk.id
    member = StaffMember(name="NV", status="ACTIVE")
    w.db.add(member)
    w.db.flush()
    w.db.add_all([
        StaffCustomerAssignment(staff_id=member.id, customer_id=cid),
        TelegramMessage(chat_id="555", customer_id=cid, direction="INBOUND", text="xin chào"),
        TelegramBotConfig(staff_customer_scope=json.dumps({"77": {"name": "NV", "customer_ids": [w.customers[0].id, cid]}})),
        Approval(entity_type="CUSTOMER_SHEET_SCHEDULE", entity_id=str(cid), status="PENDING", requested_by="x"),
    ])
    w.staff.assigned_customer_ids = [w.customers[0].id, cid]
    w.db.commit()
    add_row(w, T["client_balances"], customer_id=cid, currency="VND", amount=Decimal("0"))
    app_settings.set_customer_fee_for_month(w.db, cid, "2026-12", Decimal("0.09"))
    app_settings.set_customer_fee_for_month(w.db, w.customers[0].id, "2026-12", Decimal("0.05"))
    recon._save_json_setting(w.db, "spend_recon_summary:2026-12", {str(cid): {"meta_spend_vnd": "0"}, "1": {"meta_spend_vnd": "9"}})
    w.db.commit()

    response = purge(w)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "DELETED", "customer_id": cid, "name": "test2"}
    w.db.expire_all()
    assert w.db.get(Customer, cid) is None
    for table, column in cd.customer_references():
        assert cd._count(w.db, table, table.c[column] == cid) == 0, table.name
    assert w.db.scalar(select(TelegramMessage.text)) == "xin chào"  # giữ lịch sử chat, chỉ bỏ tham chiếu
    assert w.staff.assigned_customer_ids == [w.customers[0].id]
    scope = json.loads(w.db.scalar(select(TelegramBotConfig.staff_customer_scope)))
    assert scope["77"]["customer_ids"] == [w.customers[0].id]
    assert w.db.scalar(select(Approval.status)) == "REVOKED"
    # ID có thể được cấp lại: khách mới không được thừa hưởng phí/cache cũ, khách khác giữ nguyên
    assert app_settings.get_customer_fee_for_month(w.db, cid, "2026-12", "0.04") == Decimal("0.04")
    assert app_settings.get_customer_fee_for_month(w.db, w.customers[0].id, "2026-12", "0.04") == Decimal("0.05")
    assert set(recon.get_spend_recon_cache(w.db, "2026-12")) == {1}

    log = w.db.scalar(select(AuditLog).where(AuditLog.action == "customer_permanently_deleted"))
    assert (log.actor, log.entity_id) == ("owner", str(cid))
    assert (log.detail["id"], log.detail["name"], log.detail["reason"]) == (cid, "test2", "Khách tạo thử")
    assert log.detail["removed"] == {"staff_customer_assignments": 1, "client_balances": 1}
    assert log.detail["detached"] == {"telegram_messages": 1}
    assert "SECRET" not in json.dumps(log.detail)


@pytest.mark.parametrize("key", sorted(cd.BLOCKING) + sorted(cd.BLOCKING_WHILE_LIVE))
def test_each_important_reference_blocks_with_409_and_nothing_changes(junk, key):
    w, (name, column) = junk, key
    values = {column: w.junk.id}
    if key in cd.BLOCKING_WHILE_LIVE:
        flag, label = cd.BLOCKING_WHILE_LIVE[key]
        values[flag] = Decimal("-1.5") if flag == "amount" else True
    else:
        label = cd.BLOCKING[key]
    add_row(w, T[name], **values)
    response = purge(w)
    assert response.status_code == 409, response.text
    assert f"• {label}: 1" in response.json()["detail"]
    w.db.expire_all()
    assert w.db.get(Customer, w.junk.id) is not None
    assert cd._count(w.db, T[name], T[name].c[column] == w.junk.id) == 1
    assert w.db.scalar(select(AuditLog.id).where(AuditLog.action == "customer_permanently_deleted")) is None


def test_real_customer_lists_all_blockers_in_vietnamese(workspace):
    w = workspace
    customer = w.customers[0]
    w.db.add(TopupSubmission(customer_id=customer.id, group_chat_id="-1", telegram_message_id=5, status="REJECTED"))
    w.db.commit()
    assert w.client.delete(f"/api/v1/customers/{customer.id}", headers=headers(w.owner)).json()["status"] == "DEACTIVATED"
    detail = purge(w, customer=customer).json()["detail"]
    for line in ("• Lịch sử phân công TKQC: 1", "• Chiến dịch: 1", "• Bill/phiếu nạp tiền: 1"):
        assert line in detail


def test_pending_bill_suggestion_and_recorded_sheet_spend_block(junk):
    w, cid = junk, junk.junk.id
    bill = TopupSubmission(suggested_customer_id=cid, group_chat_id="-1", telegram_message_id=5, status="PENDING")
    w.db.add(bill)
    recon._save_json_setting(w.db, "spend_recon_summary:2026-11", {str(cid): {"sheet_spend_vnd": "1500000"}})
    w.db.commit()
    detail = purge(w).json()["detail"]
    assert "• Bill chờ duyệt được gợi ý cho khách: 1" in detail
    assert "• Kỳ đối soát đã ghi nhận chi tiêu: 1" in detail


def test_disabled_access_key_is_removed_not_widened_to_internal_key(junk):
    w, table = junk, T["extension_access_keys"]
    add_row(w, table, customer_id=w.junk.id, is_active=False)
    assert purge(w).status_code == 200
    assert cd._count(w.db, table) == 0


def test_failure_midway_rolls_back_everything(junk, monkeypatch):
    w, cid = junk, junk.junk.id
    w.db.add(TelegramMessage(chat_id="555", customer_id=cid, direction="INBOUND", text="giữ"))
    w.db.commit()

    def boom(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(cd, "_forget_soft_references", boom)
    with pytest.raises(RuntimeError):
        purge(w)
    w.db.expire_all()
    assert w.db.get(Customer, cid) is not None
    assert w.db.scalar(select(TelegramMessage.customer_id)) == cid


def test_active_customer_missing_reason_and_unknown_id_are_refused(junk):
    w = junk
    active = purge(w, customer=w.customers[1])
    assert active.status_code == 409 and "vô hiệu hóa trước" in active.json()["detail"]
    assert purge(w, reason="  ").status_code == 422
    assert w.client.delete("/api/v1/customers/99999?permanent=true&reason=x", headers=headers(w.owner)).status_code == 404
    assert w.db.get(Customer, w.junk.id) is not None


def test_staff_and_anonymous_cannot_delete_or_restore(junk):
    w = junk
    w.staff.assigned_customer_ids = [w.junk.id]  # kể cả khách trong phạm vi được giao
    w.db.commit()
    assert purge(w, user=w.staff).status_code == 403
    assert w.client.post(f"/api/v1/customers/{w.junk.id}/restore", headers=headers(w.staff)).status_code == 403
    remote = {"origin": "https://example.invalid"}
    assert w.client.post(f"/api/v1/customers/{w.junk.id}/restore", headers=remote).status_code in (401, 403)
    w.db.expire_all()
    assert w.db.get(Customer, w.junk.id).is_active is False


def test_restore_reactivates_once_and_keeps_sheet_approval_revoked(junk):
    w = junk
    w.db.add(Approval(entity_type="CUSTOMER_SHEET_SCHEDULE", entity_id=str(w.junk.id), status="REVOKED", requested_by="x"))
    w.db.commit()
    path = f"/api/v1/customers/{w.junk.id}/restore"
    for _ in range(2):
        response = w.client.post(path, headers=headers(w.owner))
        assert response.json() == {"status": "RESTORED", "customer_id": w.junk.id, "is_active": True}
    logs = w.db.scalars(select(AuditLog).where(AuditLog.action == "customer_restored")).all()
    assert [log.actor for log in logs] == ["owner"]
    assert w.db.scalar(select(Approval.status)) == "REVOKED"
    assert w.client.post("/api/v1/customers/99999/restore", headers=headers(w.owner)).status_code == 404


def test_restore_refused_when_telegram_chat_now_belongs_to_another_customer(junk):
    w = junk
    w.customers[0].telegram_chat_id = "555"
    w.db.commit()
    response = w.client.post(f"/api/v1/customers/{w.junk.id}/restore", headers=headers(w.owner))
    assert response.status_code == 409 and "Telegram Chat ID" in response.json()["detail"]
    w.db.expire_all()
    assert w.db.get(Customer, w.junk.id).is_active is False
