"""D-113: Kho & bán nguyên liệu. Google Sheets được giả lập (connector giả), không gọi mạng."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.v1.materials import router as materials_router
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.materials import (
    MaterialAdAccountAssignment, MaterialBuyer, MaterialFundEntry, MaterialPurchase, MaterialSale, MaterialVia,
)
from app.models.staff import StaffCustomerAssignment, StaffMember, StaffUser
from app.models.via import SyncedAdAccount, ViaProfile
from app.services import materials as svc
from app.services import materials_import as importer

SECRETS = {"fb_password": "Pw!Secret-123", "two_fa": "JBSWY3DPEHPK3PXP", "email_password": "MailPw#999",
           "cookie": "c_user=1;xs=SECRETCOOKIE", "token": "EAAGSECRETTOKEN"}


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "materials-fixture-signing-key")
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())
    admin = StaffUser(username="mat-admin", role="ADMIN", password_hash="fixture", is_active=True)
    staff = StaffUser(username="mat-staff", role="STAFF_OPS", password_hash="fixture", is_active=True)
    db.add_all([admin, staff])
    db.flush()
    mine = Customer(name="Khach Trong Pham Vi")
    other = Customer(name="Khach Ngoai Pham Vi")
    db.add_all([mine, other])
    db.flush()
    staff.permissions = ["can_manage_materials"]
    member = StaffMember(name="Mat staff", user_id=staff.id, telegram_chat_id="777")
    db.add(member)
    db.flush()
    db.add(StaffCustomerAssignment(staff_id=member.id, customer_id=mine.id, is_active=True))
    db.commit()
    app = FastAPI()
    app.include_router(materials_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    return SimpleNamespace(db=db, admin=admin, staff=staff, mine=mine, other=other, client=TestClient(app),
                           auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def call(ctx, method, url, user=None, **kw):
    return getattr(ctx.client, method)(f"/api/v1/materials{url}", headers=ctx.auth(user or ctx.admin), **kw)


def sale(ctx, **kw):
    body = {"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 2, "unit_price_usd": "5", "buyer_name": "Anh Lẻ", **kw}
    return call(ctx, "post", "/sales", json=body)


# ---------------------------------------------------------------- mã hóa & reveal
def test_via_secrets_encrypted_masked_in_list_and_reveal_is_admin_only_and_audited(ctx):
    created = call(ctx, "post", "/vias", json={"fb_uid": "100001", "email": "a@hotmail.com", **SECRETS})
    assert created.status_code == 201, created.text
    row = ctx.db.scalars(select(MaterialVia)).one()
    stored = " ".join(filter(None, [row.fb_password_enc, row.two_fa_enc, row.email_password_enc, row.cookie_enc, row.token_enc]))
    assert all(plain not in stored for plain in SECRETS.values())  # DB không chứa plaintext
    for resp in (created, call(ctx, "get", "/vias"), call(ctx, "get", "/vias", user=ctx.staff)):
        assert resp.status_code == 200 or resp.status_code == 201
        assert all(plain not in resp.text for plain in SECRETS.values()) and "_enc" not in resp.text
    listing = call(ctx, "get", "/vias").json()[0]
    assert listing["has_fb_password"] and listing["has_cookie"] and listing["email"] == "a@hotmail.com"
    assert call(ctx, "post", f"/vias/{row.id}/reveal", user=ctx.staff).status_code == 403
    revealed = call(ctx, "post", f"/vias/{row.id}/reveal")
    assert revealed.status_code == 200 and revealed.json()["fb_password"] == SECRETS["fb_password"] and revealed.json()["token"] == SECRETS["token"]
    log = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_REVEALED")).one()
    assert log.actor == "mat-admin" and log.entity_id == str(row.id) and not any(v in str(log.detail) for v in SECRETS.values())
    assert call(ctx, "post", "/vias/999/reveal").status_code == 404


def test_via_write_is_admin_only_and_patch_audit_never_stores_values(ctx):
    assert call(ctx, "post", "/vias", user=ctx.staff, json={"fb_uid": "100002"}).status_code == 403
    via_id = call(ctx, "post", "/vias", json={"fb_uid": "100002"}).json()["id"]
    assert call(ctx, "patch", f"/vias/{via_id}", user=ctx.staff, json={"status": "DIE"}).status_code == 403
    assert call(ctx, "patch", f"/vias/{via_id}", json={"status": "DIE", "cookie": "NEWCOOKIE"}).json()["has_cookie"] is True
    assert "NEWCOOKIE" not in str([a.detail for a in ctx.db.scalars(select(AuditLog))])
    assert call(ctx, "post", "/vias", json={"fb_uid": "100002"}).status_code == 409


def test_missing_master_key_refuses_to_store_secrets(ctx, monkeypatch):
    monkeypatch.setattr(settings, "exchange_master_key", "")
    res = call(ctx, "post", "/vias", json={"fb_uid": "100003", "cookie": "x"})
    assert res.status_code == 503 and ctx.db.scalars(select(MaterialVia)).all() == []


# ---------------------------------------------------------------- khách lẻ
def test_retail_buyer_never_creates_customer_but_appears_in_report_and_link_customer_moves_rows(ctx):
    before = ctx.db.scalar(select(func.count()).select_from(Customer))
    assert sale(ctx, buyer_name="  Anh   Lẻ ").status_code == 201
    assert sale(ctx, buyer_name="anh lẻ", quantity=1).status_code == 201  # cùng khách (không phân biệt hoa/thường)
    assert call(ctx, "post", "/sales", json={"sale_date": "2026-12-06", "item_type": "PAGE", "quantity": 1, "unit_price_usd": "5",
                                              "customer_id": ctx.mine.id, "payment_status": "PAID"}).status_code == 201
    assert ctx.db.scalar(select(func.count()).select_from(Customer)) == before
    assert ctx.db.scalar(select(func.count()).select_from(MaterialBuyer)) == 1
    report = call(ctx, "get", "/report", params={"month": "2026-12"}).json()
    assert report["total_revenue_usd"] == "20.00" and report["paid_revenue_usd"] == "5.00" and report["unpaid_debt_usd"] == "15.00"
    assert [(d["kind"], d["label"], d["debt_usd"]) for d in report["debts"]] == [("RETAIL", "Anh Lẻ", "15.00")]
    assert len(call(ctx, "get", "/sales", params={"kind": "RETAIL"}).json()) == 2
    assert len(call(ctx, "get", "/sales", params={"kind": "CRM"}).json()) == 1
    buyer = ctx.db.scalars(select(MaterialBuyer)).one()
    linked = call(ctx, "post", f"/buyers/{buyer.id}/link-customer", json={"customer_id": ctx.other.id})
    assert linked.status_code == 200 and linked.json()["moved"]["sales"] == 2 and linked.json()["linked_customer_id"] == ctx.other.id
    assert call(ctx, "post", f"/buyers/{buyer.id}/link-customer", user=ctx.staff, json={"customer_id": ctx.other.id}).status_code == 403
    assert call(ctx, "post", f"/buyers/{buyer.id}/link-customer", json={"customer_id": 99999}).status_code == 404
    report = call(ctx, "get", "/report", params={"month": "2026-12"}).json()
    assert report["debts"][0]["kind"] == "CRM" and report["debts"][0]["label"] == ctx.other.name
    assert ctx.db.scalar(select(func.count()).select_from(Customer)) == before


def test_sale_validation_party_and_decimal_total(ctx):
    both = call(ctx, "post", "/sales", json={"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 1, "unit_price_usd": "5",
                                              "customer_id": ctx.mine.id, "buyer_name": "X"})
    assert both.status_code == 422
    assert call(ctx, "post", "/sales", json={"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 1, "unit_price_usd": "5"}).status_code == 422
    for bad in ({"quantity": 0}, {"unit_price_usd": "0"}, {"unit_price_usd": "-1"}, {"item_type": "BM"}):
        assert sale(ctx, **bad).status_code == 422
    res = sale(ctx, quantity=3, unit_price_usd="0.1").json()
    assert Decimal(res["total_usd"]) == Decimal("0.3")  # không lỗi float 0.30000000000000004
    patched = call(ctx, "patch", f"/sales/{res['id']}", json={"unit_price_usd": "7.5", "quantity": 4, "sale_date": "2027-01-02"}).json()
    assert (patched["total_usd"], patched["month_key"]) == ("30.00", "2027-01")  # đổi giá/tháng chỉ ảnh hưởng dòng này
    other = sale(ctx, quantity=2, unit_price_usd="5").json()
    assert other["total_usd"] == "10.00" and other["month_key"] == "2026-12"


def test_delete_requires_admin_and_keeps_snapshot_in_audit(ctx):
    sid = sale(ctx).json()["id"]
    assert call(ctx, "delete", f"/sales/{sid}", user=ctx.staff).status_code == 403
    assert call(ctx, "delete", f"/sales/{sid}").status_code == 200
    assert ctx.db.scalars(select(MaterialSale)).all() == []
    assert ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_SALE_DELETED")).one().detail["quantity"] == 2


# ---------------------------------------------------------------- RBAC Staff
def test_staff_forbidden_on_report_import_cost_and_settings(ctx):
    forbidden = [("get", "/report", None), ("get", "/purchases", None), ("get", "/fund-entries", None), ("get", "/settings", None),
                 ("post", "/purchases", {"purchase_date": "2026-12-01", "item_category": "VIA", "unit_price_vnd": "1", "quantity": 1}),
                 ("post", "/fund-entries", {"entry_date": "2026-12-01", "amount_vnd": "1"}), ("put", "/settings/rate", {"rate": "26000"}),
                 ("post", "/import/preview", {}), ("post", "/import/confirm", {"mappings": []})]
    for method, url, body in forbidden:
        res = call(ctx, method, url, user=ctx.staff, **({"json": body} if body is not None else {}))
        assert res.status_code == 403, (method, url, res.text)
    assert ctx.client.get("/api/v1/materials/sales").status_code == 401  # chưa đăng nhập


def test_staff_scope_on_sales_and_assignments(ctx):
    ok = call(ctx, "post", "/sales", user=ctx.staff, json={"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 1,
                                                          "unit_price_usd": "5", "customer_id": ctx.mine.id})
    assert ok.status_code == 201
    assert call(ctx, "post", "/sales", user=ctx.staff, json={"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 1,
                                                           "unit_price_usd": "5", "customer_id": ctx.other.id}).status_code == 403
    hidden = call(ctx, "post", "/sales", json={"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 1, "unit_price_usd": "5",
                                               "customer_id": ctx.other.id}).json()
    assert call(ctx, "patch", f"/sales/{hidden['id']}", user=ctx.staff, json={"quantity": 9}).status_code == 403
    assert [s["id"] for s in call(ctx, "get", "/sales", user=ctx.staff).json()] == [ok.json()["id"]]
    assert len(call(ctx, "get", "/sales").json()) == 2
    assert call(ctx, "post", "/assignments", user=ctx.staff, json={"ad_account_id": "act_555", "customer_id": ctx.other.id}).status_code == 403
    mine = call(ctx, "post", "/assignments", user=ctx.staff, json={"ad_account_id": "act_555", "customer_id": ctx.mine.id, "via_fb_uid": "100001"})
    assert mine.status_code == 201 and mine.json()["ad_account_id"] == "555"
    assert call(ctx, "post", "/assignments", json={"ad_account_id": "777", "customer_id": ctx.other.id}).status_code == 201
    assert [a["ad_account_id"] for a in call(ctx, "get", "/assignments", user=ctx.staff).json()] == ["555"]


def test_assignment_shows_smit_status_and_flags_mismatch(ctx):
    profile = ViaProfile(uid="900", profile_name="p", profile_dir="/tmp/p900", user_agent="ua", encrypted_credentials="x")
    ctx.db.add(profile)
    ctx.db.flush()
    ctx.db.add(SyncedAdAccount(via_profile_id=profile.id, act_id="act_123456", name="TK", status_dot="DIE"))
    ctx.db.commit()
    call(ctx, "post", "/assignments", json={"ad_account_id": "123456", "status": "LIVE", "buyer_name": "Lẻ"})
    call(ctx, "post", "/assignments", json={"ad_account_id": "act_999999", "status": "LIVE"})
    rows = {r["ad_account_id"]: r for r in call(ctx, "get", "/assignments").json()}
    assert (rows["123456"]["crm_live_status"], rows["123456"]["status_mismatch"]) == ("DIE", True)
    assert (rows["999999"]["crm_live_status"], rows["999999"]["status_mismatch"]) == (None, False)


# ---------------------------------------------------------------- báo cáo Decimal
def seed_report(ctx):
    db = ctx.db
    db.add_all([
        MaterialPurchase(purchase_date=date(2026, 12, 1), month_key="2026-12", item_category="VIA XMDT", unit_price_vnd=Decimal(200000),
                         quantity=50, total_vnd=Decimal(10000000)),
        MaterialPurchase(purchase_date=date(2026, 12, 2), month_key="2026-12", item_category="TKQC", unit_price_vnd=Decimal(325900),
                         quantity=1, total_vnd=Decimal(325900)),
        MaterialFundEntry(entry_date=date(2026, 12, 1), month_key="2026-12", amount_vnd=Decimal(15000000), status="DONE"),
        MaterialFundEntry(entry_date=date(2026, 12, 3), month_key="2026-12", amount_vnd=Decimal(5000000), status="PENDING"),
    ])
    db.commit()
    assert sale(ctx, quantity=1, unit_price_usd="403.85", payment_status="PAID", item_type="TKQC").status_code == 201
    assert sale(ctx, buyer_name="Khách B", quantity=1, unit_price_usd="107.15").status_code == 201


def test_report_matches_bao_cao_sample_with_decimal(ctx):
    seed_report(ctx)
    rep = call(ctx, "get", "/report", params={"month": "2026-12", "exchange_rate": "26000"}).json()
    assert (rep["total_purchase_vnd"], rep["total_purchase_usd"]) == ("10325900", "397.15")
    assert (rep["total_revenue_usd"], rep["total_revenue_vnd"]) == ("511.00", "13286000")
    assert (rep["paid_revenue_usd"], rep["unpaid_debt_usd"]) == ("403.85", "107.15")
    assert (rep["expected_profit_usd"], rep["expected_profit_vnd"]) == ("113.85", "2960100")
    assert (rep["realized_profit_usd"], rep["realized_profit_vnd"]) == ("6.70", "174200")
    assert (rep["total_fund_vnd"], rep["pending_fund_vnd"]) == ("15000000", "5000000")  # chỉ DONE tính vào số vốn
    assert (rep["fund_balance_vnd"], rep["fund_balance_usd"]) == ("15174200", "583.62")
    assert rep["profit_margin_pct"] == "28.67" and round(Decimal(rep["profit_margin_pct"]), 1) == Decimal("28.7")
    assert rep["sales_by_item"] == {"TKQC": {"quantity": 1, "total_usd": "403.85"}, "VIA": {"quantity": 1, "total_usd": "107.15"}}
    assert rep["purchases_by_item"]["VIA XMDT"] == {"quantity": 50, "total_vnd": "10000000"}
    assert [(d["label"], d["kind"], d["debt_usd"]) for d in rep["debts"]] == [("Khách B", "RETAIL", "107.15")]


def test_report_rate_default_override_empty_and_all_months(ctx):
    empty = call(ctx, "get", "/report", params={"month": "2026-11"}).json()
    assert empty["profit_margin_pct"] is None and empty["exchange_rate"] == "26000" and empty["total_revenue_usd"] == "0.00"  # chia 0 an toàn
    seed_report(ctx)
    assert call(ctx, "put", "/settings/rate", json={"rate": "25000", "month": "2026-12"}).status_code == 200
    assert call(ctx, "get", "/report", params={"month": "2026-12"}).json()["exchange_rate"] == "25000"
    assert call(ctx, "get", "/report", params={"month": "ALL"}).json()["exchange_rate"] == "26000"
    assert call(ctx, "get", "/report", params={"month": "2026-12", "exchange_rate": "30000"}).json()["total_purchase_usd"] == "344.20"
    assert call(ctx, "get", "/report", params={"month": "2026-13"}).status_code == 422
    assert call(ctx, "get", "/report", params={"exchange_rate": "0"}).status_code == 422
    assert call(ctx, "put", "/settings/rate", json={"rate": "-1"}).status_code == 422


def test_purchase_and_fund_crud_decimal_and_filters(ctx):
    res = call(ctx, "post", "/purchases", json={"purchase_date": "2026-12-02", "item_category": " MỒI ", "unit_price_vnd": "12345.5", "quantity": 3})
    assert res.status_code == 201 and res.json()["total_vnd"] == "37037" and res.json()["item_category"] == "MỒI"  # ROUND_HALF_UP 37036.5
    pid = res.json()["id"]
    assert call(ctx, "patch", f"/purchases/{pid}", json={"quantity": 2, "payment_status": "UNPAID"}).json()["total_vnd"] == "24691"
    assert len(call(ctx, "get", "/purchases", params={"month": "2026-12", "payment_status": "UNPAID"}).json()) == 1
    assert call(ctx, "post", "/purchases", json={"purchase_date": "2026-12-02", "item_category": "x", "unit_price_vnd": "1", "quantity": 0}).status_code == 422
    fid = call(ctx, "post", "/fund-entries", json={"entry_date": "2026-12-04", "amount_vnd": "5000000"}).json()["id"]
    assert call(ctx, "patch", f"/fund-entries/{fid}", json={"status": "PENDING"}).json()["status"] == "PENDING"
    assert call(ctx, "delete", f"/fund-entries/{fid}").status_code == 200 and call(ctx, "delete", f"/purchases/{pid}").status_code == 200


# ---------------------------------------------------------------- import Google Sheet
VIA_TAB = [["STT", "UID", "MK", "2FA", "Email", "Pass Mail", "Mail khôi phục", "Cookie", "Token", "Trạng thái", "Job bán", "Ghi chú"],
           ["1", "100001", "pw-1", "TWOFA1", "v1@hotmail.com", "mailpw1", "bk1@x.com", "ck1", "EAAG1", "LIVE", "Khach Trong Pham Vi", ""],
           ["2", "100002", "pw-2", "", "v2@hotmail.com", "mailpw2", "", "", "", "DIE", "Anh Lẻ", "bị khóa"],
           ["3", "100001", "dup", "", "", "", "", "", "", "", "", ""],
           ["4", "", "", "", "", "", "", "", "", "", "", ""]]
TKQC_TAB = [["Ngày", "ID VIA", "ID TKQC", "Tên TK", "Khách", "Trạng thái", "v"],
            ["01/12/2026", "100001", "act_1111", "TK Một", "Khach Trong Pham Vi", "LIVE", ""],
            ["02/12/2026", "100002", "2222", "TK Hai", "Anh Lẻ", "DIE", "v"],
            ["03/12/2026", "100002", "abc", "TK Lỗi", "Anh Lẻ", "LIVE", ""]]
BAN_T11 = [["BÁN T11"], ["Ngày", "JOB", "VIA 7$", "PAGE 5$", "Thành tiền", "Thanh toán"],
           ["05/11/2026", "Khach Trong Pham Vi", "3", "", "21", "DONE"],
           ["06/11/2026", "Anh Lẻ", "", "2", "10", "CHƯA TT"],
           ["Tổng", "", "3", "2", "31", ""]]
BAN_T12 = [["Ngày", "Khách", "TKQC 10$", "VIA 5$", "PAGE 5$", "THÀNH TIỀN", "TT"],
           ["01/12/2026", "Anh Lẻ", "2", "1", "", "25", "DONE"],
           ["01/12/2026", "Anh Lẻ", "2", "1", "", "25", "DONE"],  # dòng giống hệt: vẫn là 2 đơn khác nhau
           ["02/12", "Khách Mới", "1", "", "", "10", "CHƯA TT"],
           ["", "Thiếu Ngày", "1", "", "", "10", ""]]
BAN_T9 = [["lung tung"], ["a", "b"]]


class FakeSheet:
    def __init__(self, tabs):
        self.tabs = tabs

    def list_sheets(self):
        return [{"title": t, "hidden": False} for t in self.tabs] + [{"title": "BÁO CÁO", "hidden": False}, {"title": "BÁN T10", "hidden": True}]

    def read_grid(self, title):
        return {"title": title, "rows": self.tabs[title]}


@pytest.fixture
def sheet(monkeypatch):
    fake = FakeSheet({"INFO VIA": VIA_TAB, "INFO TKQC": TKQC_TAB, "BÁN T11": BAN_T11, "BÁN T12": BAN_T12, "BÁN T9": BAN_T9})
    monkeypatch.setattr(importer, "build_connector", lambda sid: fake)
    return fake


def test_parser_reads_both_ban_layouts_and_prices_from_headers():
    parsed = importer.parse_workbook(FakeSheet({"INFO VIA": VIA_TAB, "INFO TKQC": TKQC_TAB, "BÁN T11": BAN_T11, "BÁN T12": BAN_T12, "BÁN T9": BAN_T9}), 2026)
    tabs = {t["title"]: t for t in parsed["tabs"]}
    assert tabs["BÁN T9"]["status"] == "UNRECOGNIZED" and tabs["BÁO CÁO"]["status"] == "IGNORED" and tabs["BÁN T10"]["status"] == "IGNORED"
    t11 = [s for s in parsed["sales"] if s["tab"] == "BÁN T11"]
    assert [(s["item_type"], s["quantity"], s["unit_price_usd"], s["payment_status"]) for s in t11] == [
        ("VIA", 3, Decimal("7"), "PAID"), ("PAGE", 2, Decimal("5"), "UNPAID")]
    t12 = [s for s in parsed["sales"] if s["tab"] == "BÁN T12"]
    assert sorted((s["item_type"], s["quantity"], s["unit_price_usd"]) for s in t12 if s["buyer_name"] == "Anh Lẻ") == [
        ("TKQC", 2, Decimal("10")), ("TKQC", 2, Decimal("10")), ("VIA", 1, Decimal("5")), ("VIA", 1, Decimal("5"))]
    assert len({s["source_key"] for s in t12}) == len(t12)  # dòng giống nhau vẫn có khóa riêng
    assert next(s for s in t12 if s["buyer_name"] == "Khách Mới")["sale_date"] == date(2026, 12, 2)
    assert tabs["BÁN T12"]["skipped_rows"] == 1 and "ngày" in tabs["BÁN T12"]["skipped_samples"][0]["reason"]
    assert tabs["BÁN T11"]["columns"]["qty:VIA 7$"] == "VIA × 7$"
    assert [v["fb_uid"] for v in parsed["vias"]] == ["100001", "100002"] and tabs["INFO VIA"]["skipped_rows"] == 2
    assert [a["ad_account_id"] for a in parsed["assignments"]] == ["1111", "2222"] and tabs["INFO TKQC"]["skipped_rows"] == 1
    assert parsed["assignments"][0]["assigned_date"] == date(2026, 12, 1) and parsed["assignments"][1]["flag_note"] == "v"


def test_import_preview_suggests_mapping_and_confirm_is_idempotent(ctx, sheet):
    prev = call(ctx, "post", "/import/preview", json={"default_year": 2026})
    assert prev.status_code == 200, prev.text
    data = prev.json()
    assert data["spreadsheet_id"] == importer.DEFAULT_SPREADSHEET_ID and data["totals"] == {"vias": 2, "assignments": 2, "sales": 7}
    suggestion = {b["name"]: b["suggestion"] for b in data["buyers"]}
    assert suggestion["Khach Trong Pham Vi"]["action"] == "CRM" and suggestion["Khach Trong Pham Vi"]["customer_id"] == ctx.mine.id
    assert suggestion["Anh Lẻ"] == {"action": "RETAIL"}
    assert ctx.db.scalars(select(MaterialSale)).all() == [] and ctx.db.scalars(select(MaterialVia)).all() == []  # preview không ghi
    customers = ctx.db.scalar(select(func.count()).select_from(Customer))
    unmapped = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": [{"name": "Anh Lẻ", "action": "RETAIL"}]})
    assert unmapped.status_code == 422 and "chưa được map" in unmapped.json()["detail"]
    assert ctx.db.scalars(select(MaterialSale)).all() == []
    mappings = [{"name": s["name"], "action": s["suggestion"]["action"], "customer_id": s["suggestion"].get("customer_id")} for s in data["buyers"]]
    mappings = [{**m, "action": "IGNORE"} if m["name"] == "Khách Mới" else m for m in mappings]
    first = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings})
    assert first.status_code == 200, first.text
    stats = first.json()["stats"]
    assert stats["vias"]["created"] == 2 and stats["assignments"]["created"] == 2 and stats["sales"]["created"] == 6 and stats["sales"]["ignored"] == 1
    counts = lambda: (ctx.db.scalar(select(func.count()).select_from(MaterialSale)), ctx.db.scalar(select(func.count()).select_from(MaterialVia)),
                      ctx.db.scalar(select(func.count()).select_from(MaterialAdAccountAssignment)))
    assert counts() == (6, 2, 2)
    second = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings}).json()["stats"]
    assert counts() == (6, 2, 2)  # chạy lại không nhân đôi
    assert second["vias"] == {"created": 0, "updated": 0, "unchanged": 2} and second["sales"]["created"] == 0 and second["assignments"]["created"] == 0
    # khách lẻ → material_buyers, KHÔNG vào customers
    assert ctx.db.scalar(select(func.count()).select_from(Customer)) == customers
    assert [b.name for b in ctx.db.scalars(select(MaterialBuyer))] == ["Anh Lẻ"]
    via = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "100001"))
    assert via.customer_id == ctx.mine.id and via.status == "LIVE" and via.fb_password_enc != "pw-1" and "pw-1" not in (via.cookie_enc or "")
    assert svc.decrypt_secret(via.fb_password_enc) == "pw-1" and svc.decrypt_secret(via.token_enc) == "EAAG1" and via.email == "v1@hotmail.com"
    assert ctx.db.scalar(select(MaterialVia.status).where(MaterialVia.fb_uid == "100002")) == "DIE"
    assignment = ctx.db.scalar(select(MaterialAdAccountAssignment).where(MaterialAdAccountAssignment.ad_account_id == "1111"))
    assert assignment.via_id == via.id and assignment.customer_id == ctx.mine.id
    report = call(ctx, "get", "/report", params={"month": "2026-12"}).json()
    assert report["total_revenue_usd"] == "50.00" and report["paid_revenue_usd"] == "50.00"  # 2×(2×10+1×5); 'Khách Mới' bị bỏ qua
    assert "pw-1" not in str([a.detail for a in ctx.db.scalars(select(AuditLog))])


def test_import_updates_changed_via_secret_and_reports_sheet_errors(ctx, sheet, monkeypatch):
    mappings = [{"name": n, "action": "RETAIL"} for n in ("Khach Trong Pham Vi", "Anh Lẻ", "Khách Mới")]
    call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings})
    VIA_TAB[1][2] = "pw-1-changed"
    try:
        stats = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings}).json()["stats"]
    finally:
        VIA_TAB[1][2] = "pw-1"
    assert stats["vias"]["updated"] == 1
    via = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "100001"))
    ctx.db.refresh(via)
    assert svc.decrypt_secret(via.fb_password_enc) == "pw-1-changed"
    from app.connectors.sheets import SheetsAPIError
    def boom(sid):
        raise SheetsAPIError("quota", status_code=429)
    monkeypatch.setattr(importer, "build_connector", boom)
    assert call(ctx, "post", "/import/preview", json={}).status_code == 502
    assert call(ctx, "post", "/import/preview", json={"spreadsheet_url": "not a url"}).status_code == 422


def test_import_confirm_rolls_back_on_failure(ctx, sheet, monkeypatch):
    mappings = [{"name": n, "action": "RETAIL"} for n in ("Khach Trong Pham Vi", "Anh Lẻ", "Khách Mới")]
    def explode(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(importer.svc, "sale_total", explode)
    with pytest.raises(RuntimeError):
        call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings})
    assert ctx.db.scalars(select(MaterialSale)).all() == [] and ctx.db.scalars(select(MaterialVia)).all() == []


# ---------------------------------------------------------------- guard toàn cục (default-deny)
def test_global_guard_allows_staff_only_with_permission_and_only_safe_routes(ctx):
    from fastapi import HTTPException, Request
    from fastapi.security import HTTPAuthorizationCredentials
    from app.core.security import authorize_staff_route

    def guard(user, path, method="GET"):
        req = Request({"type": "http", "method": method, "path": path, "headers": [], "query_string": b"",
                       "client": ("203.0.113.9", 1), "server": ("x", 80), "scheme": "https"})
        cred = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_access_token(user.id, token_version=user.token_version))
        return authorize_staff_route(req, cred, ctx.db)

    for method, path in [("GET", "/sales"), ("POST", "/sales"), ("PATCH", "/sales/3"), ("GET", "/assignments"), ("POST", "/assignments"),
                         ("GET", "/buyers"), ("POST", "/buyers"), ("PATCH", "/buyers/2"), ("GET", "/vias")]:
        assert guard(ctx.staff, f"/api/v1/materials{path}", method) is None, (method, path)
    for method, path in [("GET", "/report"), ("GET", "/purchases"), ("GET", "/fund-entries"), ("DELETE", "/sales/3"), ("POST", "/vias"),
                         ("POST", "/vias/3/reveal"), ("POST", "/buyers/2/link-customer"), ("POST", "/import/preview"), ("GET", "/settings")]:
        with pytest.raises(HTTPException) as exc:
            guard(ctx.staff, f"/api/v1/materials{path}", method)
        assert exc.value.status_code == 403, (method, path)
    ctx.staff.permissions = ["can_send_telegram"]
    with pytest.raises(HTTPException):
        guard(ctx.staff, "/api/v1/materials/sales")
    assert guard(ctx.admin, "/api/v1/materials/report") is None
