"""D-107: cột phải /inbox (ngữ cảnh khách) + ghi chú nội bộ + RBAC theo resolve_staff_scope."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1.inbox import router as inbox_router
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.prepaid import ClientBalance
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser
from app.models.team import Team
from app.models.telegram import TelegramMessage, TopupSubmission
from app.models.via import SyncedAdAccount, ViaProfile
from app.services import inbox as svc
from app.services.spend_reconciliation import _save_json_setting

GROUP, PRIV, PRIV2, OTHER_PRIV = "-100830001", "5001", "5002", "6001"
MONTH = datetime.now(svc.VN_TZ).strftime("%Y-%m")


def acct(via, customer, act, name, status, **kw):
    return SyncedAdAccount(via_profile_id=via.id, customer_id=customer.id, act_id=act, name=name, status_dot=status, **kw)


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "ctx-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "local")
    admin = StaffUser(username="c-admin", role="ADMIN", password_hash="x", is_active=True)
    staff = StaffUser(username="c-staff", role="STAFF_OPS", password_hash="x", is_active=True, permissions=["can_send_telegram"])
    db.add_all([admin, staff]); db.flush()
    team = Team(name="Team Alpha"); db.add(team); db.flush()
    mine = Customer(name="Khách A", telegram_chat_id=PRIV, telegram_username="khacha", group_chat_id=GROUP, team_id=team.id,
                    allow_bot_inbox=True, fee_rate=Decimal("0.05"), public_sheet_url="https://docs.google.com/spreadsheets/d/pub",
                    internal_sheet_url="https://docs.google.com/spreadsheets/d/int",
                    extra_telegram_contacts_json='[{"chat_id": "5002", "username": "phu"}]')
    other = Customer(name="Khách B", telegram_chat_id=OTHER_PRIV)
    db.add_all([mine, other]); db.flush()
    staff.assigned_customer_ids = [mine.id]
    member = StaffMember(name="Nhân viên Lan", status="ACTIVE"); db.add(member); db.flush()
    db.add(StaffCustomerAssignment(staff_id=member.id, customer_id=mine.id, is_active=True))
    via = ViaProfile(uid="670000000001", profile_name="v", profile_dir="profiles/v", user_agent="UA", encrypted_credentials="x")
    db.add(via); db.flush()
    db.add_all([
        acct(via, mine, "act_1", "Die 1", "DIE"),
        acct(via, mine, "act_2", "Live Z", "LIVE", spend_today=1234.565, amount_spent=400, spend_cap=1000, currency="USD"),
        acct(via, mine, "act_3", "Live A", "LIVE", spend_cap=0),
        acct(via, mine, "act_4", "Warn", "WARNING"),
        acct(via, other, "act_9", "Của B", "LIVE"),
    ])
    db.add(ClientBalance(customer_id=mine.id, currency="VND", amount=Decimal("1500000")))
    db.add(ClientBalance(customer_id=mine.id, currency="USD", amount=Decimal("20")))
    for i, st in enumerate(["REJECTED", "APPROVED", "PENDING", "PENDING"]):
        db.add(TopupSubmission(customer_id=mine.id, group_chat_id=GROUP, status=st, amount=Decimal(100 + i), currency="VND",
                               created_at=datetime(2026, 12, 10 + i, tzinfo=timezone.utc), telegram_message_id=i))
    db.add(TopupSubmission(customer_id=other.id, status="PENDING", amount=Decimal("1"), currency="VND"))
    db.add(TelegramMessage(chat_id=PRIV, customer_id=mine.id, direction="INBOUND", text="hi"))
    db.commit()
    _save_json_setting(db, f"spend_recon_summary:{MONTH}", {str(mine.id): {"meta_spend_vnd": "9000000", "sheet_spend_vnd": "8500000"}})
    db.commit()
    app = FastAPI(); app.include_router(inbox_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    return SimpleNamespace(db=db, admin=admin, staff=staff, mine=mine, other=other, client=TestClient(app),
                           auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def detail(ctx, chat, user):
    r = ctx.client.get(f"/api/v1/inbox/conversations/{chat}", headers=ctx.auth(user))
    assert r.status_code == 200, r.text
    return r.json()["customers"][0]


def test_detail_has_full_context(ctx):
    c = detail(ctx, PRIV, ctx.admin)
    assert (c["team_name"], c["responsible_staff"], c["allow_bot_inbox"], c["bot_started"]) == ("Team Alpha", ["Nhân viên Lan"], True, True)
    f = c["finance"]
    assert (f["meta_spend"], f["report_spend"], f["fee_percent"], f["balances"]) == (
        "9000000", "8500000", "5", {"VND": "1500000.000000", "USD": "20.000000"})
    assert c["customer_sheet_url"].endswith("/pub") and c["internal_sheet_url"].endswith("/int")
    assert c["internal_note"] == ""


def test_accounts_live_first_with_cap_and_ids(ctx):
    accounts = detail(ctx, PRIV, ctx.admin)["ad_accounts"]
    assert [a["status"] for a in accounts] == ["LIVE", "LIVE", "WARNING", "DIE"]
    assert [a["account_id"] for a in accounts][:2] == ["act_3", "act_2"] and "act_9" not in {a["act_id"] for a in accounts}
    z = accounts[1]
    assert (z["spend_cap"], z["spend_cap_remaining"], z["total_spend"], z["currency"]) == ("1000.00", "600.00", "400.00", "USD")
    assert z["spend_today"] == "1234.57"  # ROUND_HALF_UP trên chuỗi Decimal
    assert accounts[0]["spend_cap"] is None and accounts[0]["spend_cap_remaining"] is None  # cap=0 nghĩa là không giới hạn
    d = detail(ctx, PRIV, ctx.admin)
    assert (d["live_accounts"], d["die_accounts"]) == (2, 1)


def test_recent_bills_latest_three_scoped_to_customer(ctx):
    bills = detail(ctx, PRIV, ctx.admin)["recent_bills"]
    assert [b["status"] for b in bills] == ["PENDING", "PENDING", "APPROVED"] and len(bills) == 3
    assert all(b["amount"] and b["created_at"] for b in bills)


def test_channels_list_private_extra_and_group(ctx):
    ch = detail(ctx, PRIV, ctx.admin)["channels"]
    assert {(c["chat_id"], c["type"]) for c in ch} == {(PRIV, "private"), (PRIV2, "private"), (GROUP, "group")}
    assert next(c for c in ch if c["chat_id"] == PRIV)["label"] == "#5001 · @khacha"
    # Staff trong scope thấy cùng kênh; kênh của khách khác không bao giờ xuất hiện
    staff_ch = detail(ctx, PRIV, ctx.staff)["channels"]
    assert OTHER_PRIV not in {c["chat_id"] for c in staff_ch} and PRIV in {c["chat_id"] for c in staff_ch}


def test_unstarted_customer_and_missing_cache(ctx):
    ctx.db.query(TelegramMessage).delete(); ctx.db.commit()
    assert detail(ctx, PRIV, ctx.admin)["bot_started"] is False
    ctx.db.add(TelegramMessage(chat_id=OTHER_PRIV, customer_id=ctx.other.id, direction="INBOUND", text="x")); ctx.db.commit()
    f = detail(ctx, OTHER_PRIV, ctx.admin)["finance"]
    assert f["meta_spend"] is None and f["report_spend"] is None  # không bịa số 0


def test_staff_out_of_scope_detail_403(ctx):
    assert ctx.client.get(f"/api/v1/inbox/conversations/{OTHER_PRIV}", headers=ctx.auth(ctx.staff)).status_code == 403


def test_save_note_rbac_and_audit_no_telegram(ctx):
    url = lambda cid: f"/api/v1/inbox/customers/{cid}/note"
    r = ctx.client.patch(url(ctx.mine.id), headers=ctx.auth(ctx.staff), json={"note": "  Khách VIP  "})
    assert r.status_code == 200 and r.json()["internal_note"] == "Khách VIP"
    assert detail(ctx, PRIV, ctx.admin)["internal_note"] == "Khách VIP"
    assert ctx.client.patch(url(ctx.other.id), headers=ctx.auth(ctx.staff), json={"note": "x"}).status_code == 403
    assert ctx.db.get(Customer, ctx.other.id).internal_note is None
    assert ctx.client.patch(url(ctx.other.id), headers=ctx.auth(ctx.admin), json={"note": "admin ok"}).status_code == 200
    assert ctx.client.patch(url(99999), headers=ctx.auth(ctx.admin), json={"note": "x"}).status_code == 404
    assert ctx.client.patch(url(ctx.mine.id), headers=ctx.auth(ctx.admin), json={"note": "x" * 5001}).status_code == 422
    assert ctx.client.patch(url(ctx.mine.id), json={"note": "x"}).status_code == 401
    assert len(list(ctx.db.scalars(select(AuditLog).where(AuditLog.action == "INBOX_NOTE_SAVE")))) == 2
    assert ctx.client.patch(url(ctx.mine.id), headers=ctx.auth(ctx.staff), json={"note": ""}).json()["internal_note"] == ""
    assert ctx.db.get(Customer, ctx.mine.id).internal_note is None


def test_no_secrets_in_detail(ctx):
    raw = ctx.client.get(f"/api/v1/inbox/conversations/{PRIV}", headers=ctx.auth(ctx.admin)).text
    assert "portal_token" not in raw and "token" not in raw.lower().replace("token_version", "")
