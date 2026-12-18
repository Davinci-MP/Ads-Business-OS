"""D-119: /inbox đọc chi tiêu tháng + số dư từ Sheet khách xem; /telegram tạo khách mới từ dòng chưa đồng bộ."""
from types import SimpleNamespace

from sqlalchemy import select

from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.team import Team
from app.services import dashboard_customer_finance as dcf
from app.services import inbox as inbox_svc
from tests.test_telegram_sync_api import BASE, app, ask, queue, see, web  # noqa: F401  (fixture `web`)

MONTH = "2026-12"


def test_customer_sheet_month_reads_only_public_sheet(isolated_db, monkeypatch):
    db = isolated_db
    tab = {"tab_source_totals": {"spend_vnd": {"value": "12345678", "currency": "VND"},
                                 "current_balance": {"value": "-2500000", "currency": "VND"}}}
    seen = []
    monkeypatch.setattr(dcf, "_tabs", lambda _db, targets, periods: seen.append(targets[0]) or {(targets[0].id, periods[0]): tab})
    c = Customer(name="TOMMY #4", public_sheet_url="https://docs.google.com/spreadsheets/d/abc123/edit",
                 sheet_url="https://docs.google.com/spreadsheets/d/INTERNAL/edit",
                 internal_sheet_url="https://docs.google.com/spreadsheets/d/INTERNAL2/edit")
    db.add(c); db.commit()
    out = dcf.customer_sheet_month(db, c, MONTH)
    assert out["status"] == "OK"
    assert out["monthly_spend"] == {"VND": "12345678"} and out["budget_balance"] == {"VND": "-2500000"}
    assert seen[0].sheet_url is None and seen[0].public_sheet_url.endswith("abc123/edit")  # không rơi sang Sheet nội bộ


def test_customer_sheet_month_null_states(isolated_db, monkeypatch):
    db = isolated_db
    no_link = Customer(name="Không link", sheet_url="https://docs.google.com/spreadsheets/d/INTERNAL/edit")
    linked = Customer(name="Có link", public_sheet_url="https://docs.google.com/spreadsheets/d/1xWsS7WO-D899MKrC5z-zwBQMF5s0wwPyugunwgARJYU/edit")
    db.add_all([no_link, linked]); db.commit()
    monkeypatch.setattr(dcf, "_tabs", lambda *a, **k: (_ for _ in ()).throw(AssertionError("không được đọc Sheet")))
    assert dcf.customer_sheet_month(db, no_link, MONTH) == {
        "period": MONTH, "monthly_spend": None, "budget_balance": None, "source": "Sheet khách xem", "status": "NO_SHEET"}
    monkeypatch.setattr(dcf, "_tabs", lambda *a, **k: {})
    out = dcf.customer_sheet_month(db, linked, MONTH)
    assert (out["status"], out["monthly_spend"], out["budget_balance"]) == ("NO_MONTH_TAB", None, None)


def test_inbox_detail_exposes_sheet_numbers_and_survives_read_error(web, monkeypatch):
    db, client, connector, _ = web
    c = Customer(name="TOMMY #4", telegram_chat_id="5001", public_sheet_url="https://docs.google.com/spreadsheets/d/abc123/edit")
    db.add(c); db.commit()
    monkeypatch.setattr(dcf, "customer_sheet_month", lambda _db, cust, period: {
        "period": period, "monthly_spend": {"VND": "100"}, "budget_balance": {"VND": "50"}, "source": "Sheet khách xem", "status": "OK"})
    access = SimpleNamespace()
    monkeypatch.setattr(inbox_svc, "require_chat", lambda _db, _a, chat: chat)
    monkeypatch.setattr(inbox_svc, "_channels", lambda *a, **k: [])
    monkeypatch.setattr(inbox_svc, "_responsible", lambda *a, **k: [])
    detail = inbox_svc.conversation_detail(db, access, "5001")
    fin = detail["customers"][0]["finance"]
    assert (fin["monthly_spend"], fin["budget_balance"], fin["sheet_status"]) == ({"VND": "100"}, {"VND": "50"}, "OK")
    assert fin["meta_mode"] in {"mock", "live"}
    monkeypatch.setattr(dcf, "customer_sheet_month", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    fin = inbox_svc.conversation_detail(db, access, "5001")["customers"][0]["finance"]
    assert (fin["monthly_spend"], fin["budget_balance"], fin["sheet_status"]) == (None, None, "READ_ERROR")


# ---------------------------------------------------------------- tạo khách từ unsynced
def create(client, uid, **kw):
    body = {"tg_user_id": str(uid), "name": "Khách Tạo Mới", **kw}
    return client.post(BASE + "/bindings/create-customer", json=body)


def test_create_customer_from_unsynced_binds_audits_and_leaves_queue(web):
    db, client, connector, _ = web
    team = Team(name="Team A"); db.add(team); db.commit()
    see(db, 321, "Anh Tommy", "tommy_tg")
    ask(db, connector, 322, "Người khác")
    assert "321" in queue(client)
    r = create(client, 321, team_id=team.id, fee_percent="5", currency="USD",
               public_sheet_url="https://docs.google.com/spreadsheets/d/1xWsS7WO-D899MKrC5z-zwBQMF5s0wwPyugunwgARJYU/edit")
    assert r.status_code == 200, r.text
    c = db.scalars(select(Customer).where(Customer.name == "Khách Tạo Mới")).one()
    assert (c.telegram_chat_id, c.telegram_username, c.team_id) == ("321", "tommy_tg", team.id)
    from decimal import Decimal
    assert c.fee_rate == Decimal("0.05") and c.public_sheet_url.endswith("wgARJYU/edit")
    actions = {a.action for a in db.scalars(select(AuditLog))}
    assert {"customer_created_from_unsynced", "customer_created"} <= actions
    assert "321" not in queue(client) and "322" in queue(client)


def test_create_customer_rejects_duplicate_name_and_leaves_no_orphan(web):
    db, client, connector, _ = web
    db.add(Customer(name="Khách Tạo Mới")); db.commit()
    see(db, 321, "Anh Tommy")
    r = create(client, 321)
    assert r.status_code == 400
    assert db.scalars(select(Customer).where(Customer.name == "Khách Tạo Mới")).all().__len__() == 1
    assert "321" in queue(client)


def test_create_customer_rejects_id_bound_elsewhere_and_internal_ids_without_orphan(web):
    db, client, connector, _ = web
    db.add(Customer(name="Đã giữ ID", telegram_chat_id="321")); db.commit()
    see(db, 900, "Admin nội bộ")
    r = create(client, 900, name="Orphan Check")
    assert r.status_code in (400, 409)
    assert db.scalars(select(Customer).where(Customer.name == "Orphan Check")).first() is None


def test_create_customer_not_in_queue_staff_forbidden_and_bad_input(web):
    from fastapi.testclient import TestClient
    from app.core.security import create_access_token
    db, client, _, users = web
    assert create(client, 999).status_code == 409
    see(db, 321, "Anh Tommy")
    assert create(client, 321, fee_percent="101").status_code == 422
    assert create(client, 321, team_id=9999).status_code == 422
    staff = TestClient(app, client=("203.0.113.9", 5000))
    res = staff.post(BASE + "/bindings/create-customer", json={"tg_user_id": "321", "name": "X"},
                     headers={"Authorization": "Bearer " + create_access_token(users[1].id)})
    assert res.status_code == 403
    assert db.scalars(select(Customer).where(Customer.name == "X")).first() is None
