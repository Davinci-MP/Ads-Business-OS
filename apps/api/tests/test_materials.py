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
    outsider = StaffUser(username="mat-outsider", role="STAFF_OPS", password_hash="fixture", is_active=True)  # không có can_manage_materials
    db.add_all([admin, staff, outsider])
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
    return SimpleNamespace(db=db, admin=admin, staff=staff, outsider=outsider, mine=mine, other=other, client=TestClient(app),
                           auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def call(ctx, method, url, user=None, **kw):
    return getattr(ctx.client, method)(f"/api/v1/materials{url}", headers=ctx.auth(user or ctx.admin), **kw)


def sale(ctx, **kw):
    body = {"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 2, "unit_price_usd": "5", "buyer_name": "Anh Lẻ", **kw}
    return call(ctx, "post", "/sales", json=body)


# ---------------------------------------------------------------- mã hóa & reveal
def test_via_secrets_encrypted_masked_in_list_and_reveal_needs_permission_and_is_audited(ctx):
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
    assert call(ctx, "post", f"/vias/{row.id}/reveal", user=ctx.outsider).status_code == 403
    revealed = call(ctx, "post", f"/vias/{row.id}/reveal")
    assert revealed.status_code == 200 and revealed.json()["fb_password"] == SECRETS["fb_password"] and revealed.json()["token"] == SECRETS["token"]
    log = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_REVEALED")).one()
    assert log.actor == "mat-admin" and log.entity_id == str(row.id) and not any(v in str(log.detail) for v in SECRETS.values())
    assert call(ctx, "post", "/vias/999/reveal").status_code == 404


def test_via_write_needs_materials_permission_and_patch_audit_never_stores_values(ctx):
    assert call(ctx, "post", "/vias", user=ctx.outsider, json={"fb_uid": "100002"}).status_code == 403
    via_id = call(ctx, "post", "/vias", json={"fb_uid": "100002"}).json()["id"]
    assert call(ctx, "patch", f"/vias/{via_id}", user=ctx.outsider, json={"status": "DIE"}).status_code == 403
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
    assert call(ctx, "post", f"/buyers/{buyer.id}/link-customer", user=ctx.outsider, json={"customer_id": ctx.other.id}).status_code == 403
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


def test_delete_needs_materials_permission_and_keeps_snapshot_in_audit(ctx):
    sid = sale(ctx).json()["id"]
    assert call(ctx, "delete", f"/sales/{sid}", user=ctx.outsider).status_code == 403
    assert call(ctx, "delete", f"/sales/{sid}").status_code == 200
    assert ctx.db.scalars(select(MaterialSale)).all() == []
    assert ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_SALE_DELETED")).one().detail["quantity"] == 2


# ---------------------------------------------------------------- RBAC Staff
def test_user_without_materials_permission_is_forbidden_everywhere(ctx):
    forbidden = [("get", "/report", None), ("get", "/purchases", None), ("get", "/fund-entries", None), ("get", "/settings", None),
                 ("post", "/purchases", {"purchase_date": "2026-12-01", "item_category": "VIA", "unit_price_vnd": "1", "quantity": 1}),
                 ("post", "/fund-entries", {"entry_date": "2026-12-01", "amount_vnd": "1"}), ("put", "/settings/rate", {"rate": "26000"}),
                 ("post", "/import/preview", {}), ("post", "/import/confirm", {"mappings": []})]
    for method, url, body in forbidden:
        res = call(ctx, method, url, user=ctx.outsider, **({"json": body} if body is not None else {}))
        assert res.status_code == 403, (method, url, res.text)
    assert ctx.client.get("/api/v1/materials/sales").status_code == 401  # chưa đăng nhập


def test_staff_with_permission_sees_everything_in_materials_without_customer_scope(ctx):
    mine = call(ctx, "post", "/sales", user=ctx.staff, json={"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 1, "unit_price_usd": "5", "customer_id": ctx.mine.id})
    theirs = call(ctx, "post", "/sales", user=ctx.staff, json={"sale_date": "2026-12-05", "item_type": "VIA", "quantity": 1, "unit_price_usd": "5", "customer_id": ctx.other.id})
    assert mine.status_code == theirs.status_code == 201  # không bị khóa theo khách được giao
    assert call(ctx, "patch", f"/sales/{theirs.json()['id']}", user=ctx.staff, json={"quantity": 9}).status_code == 200
    assert len(call(ctx, "get", "/sales", user=ctx.staff).json()) == 2
    a = call(ctx, "post", "/assignments", user=ctx.staff, json={"ad_account_id": "act_555", "customer_id": ctx.other.id})
    assert a.status_code == 201
    assert len(call(ctx, "get", "/assignments", user=ctx.staff).json()) == 1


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
    """Số liệu tab BÁO CÁO thật của Sheet `Nguyên Liệu` (tháng 11): vốn 10.5tr, nhập 10.326tr, bán $511 (đã thu $497, nợ $14)."""
    db = ctx.db
    nov = date(2026, 11, 15)
    db.add_all([
        MaterialPurchase(purchase_date=nov, month_key="2026-11", item_category="VIA XMDT", unit_price_vnd=Decimal(120000), quantity=86, total_vnd=Decimal(10320000)),
        MaterialPurchase(purchase_date=nov, month_key="2026-11", item_category="NAP TIỀN ĐT", unit_price_vnd=Decimal(6000), quantity=1, total_vnd=Decimal(6000)),
        MaterialFundEntry(entry_date=nov, month_key="2026-11", amount_vnd=Decimal(10500000), status="DONE"),
        MaterialFundEntry(entry_date=nov, month_key="2026-11", amount_vnd=Decimal(5000000), status="PENDING"),
    ])
    db.commit()
    assert sale(ctx, sale_date="2026-11-15", buyer_name="Tommy", quantity=71, unit_price_usd="7", payment_status="PAID").status_code == 201
    assert sale(ctx, sale_date="2026-11-25", buyer_name="nika", quantity=2, unit_price_usd="7").status_code == 201


def test_report_matches_real_bao_cao_sheet_with_decimal(ctx):
    seed_report(ctx)
    rep = call(ctx, "get", "/report", params={"month": "2026-11", "exchange_rate": "26000"}).json()
    assert (rep["total_fund_usd"], rep["total_fund_vnd"]) == ("403.85", "10500000")  # chỉ DONE; vốn chờ về hiện riêng
    assert rep["pending_fund_vnd"] == "5000000"
    assert (rep["total_purchase_usd"], rep["total_purchase_vnd"]) == ("397.15", "10326000")
    assert (rep["total_revenue_usd"], rep["total_revenue_vnd"]) == ("511.00", "13286000")
    assert (rep["paid_revenue_usd"], rep["paid_revenue_vnd"]) == ("497.00", "12922000")
    assert (rep["unpaid_debt_usd"], rep["unpaid_debt_vnd"]) == ("14.00", "364000")
    assert (rep["expected_profit_usd"], rep["expected_profit_vnd"]) == ("113.85", "2960000")
    assert (rep["realized_profit_usd"], rep["realized_profit_vnd"]) == ("99.85", "2596000")
    assert (rep["fund_balance_usd"], rep["fund_balance_vnd"]) == ("503.69", "13096000")
    assert round(Decimal(rep["profit_margin_pct"]), 1) == Decimal("28.7") and round(Decimal(rep["collection_rate_pct"]), 1) == Decimal("97.3")
    assert rep["sales_by_item"] == {"VIA": {"quantity": 73, "total_usd": "511.00"}}
    assert [(d["label"], d["kind"], d["debt_usd"]) for d in rep["debts"]] == [("nika", "RETAIL", "14.00")]


def test_report_rate_default_override_empty_and_all_months(ctx):
    empty = call(ctx, "get", "/report", params={"month": "2026-11"}).json()
    assert empty["profit_margin_pct"] is None and empty["exchange_rate"] == "26000" and empty["total_revenue_usd"] == "0.00"  # chia 0 an toàn
    seed_report(ctx)
    assert call(ctx, "put", "/settings/rate", json={"rate": "25000", "month": "2026-11"}).status_code == 200
    assert call(ctx, "get", "/report", params={"month": "2026-11"}).json()["exchange_rate"] == "25000"
    assert call(ctx, "get", "/report", params={"month": "ALL"}).json()["exchange_rate"] == "26000"
    assert call(ctx, "get", "/report", params={"month": "2026-11", "exchange_rate": "30000"}).json()["total_purchase_usd"] == "344.20"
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


# ---------------------------------------------------------------- import Google Sheet (cấu trúc thật, bí mật là giá trị giả)
VIA_TAB = [["stt", "job bán", "TÌNH TRẠNG", "ID", "MK", "2FA", "HOTMAIL", "PASS", "MAIL BACKUP", "cookie", "token"],
           ["1", "", "DIE", "61578045576039", "pw-0", "", "h0@hotmail.com", "hp0", "", "", ""],
           ["2", "Tommy", "LIVE", "61578326279333", "pw-1", "TWOFA1", "v1@hotmail.com", "hotmailpw1", "bk1@x.com", "ck1", "EAAG1"],
           ["3", "Tommy", "LIVE", "61578326279333", "dup", "", "", "", "", "", ""],
           ["4", "", "", "", "", "", "", "", "", "", ""]]
TKQC_TAB = [["NGÀY CẤP", "ID VIA", "ID TKQC", "Tên TK", "JOB", "TÌNH TRẠNG"],
            ["20/11", "61577378745245", "1092620667199200", "HT38(+7) LOCK 5 20/11", "Lock", "DIE", "v"],
            ["20/11", "61577354955263", "2073831243551982", "HT38(+7) LOCK 4 20/11", "Lock", "DIE"],
            ["21/11", "61577929643928", "act_1154885933762660", "HT38(+7) LOCK 3", "Hunter", "LIVE"],
            ["21/11", "61577929643928", "chua-co-id", "lỗi", "Hunter", "LIVE"]]
BAN_HEADER = ["NGÀY", "TKQC\n10$", "VIA\n5$", "PAGE\n5$", "THÀNH TIỀN", "Tommy", "TÌNH TRẠNG", "TỔNG", "Chưa TT", "NGÀY NHẬP", "LOẠI HÀNG",
              "ĐƠN GIÁ", "SỐ LƯỢNG", "THÀNH TIỀN", "TÌNH TRẠNG", "TỔNG", "", "NGÂN SÁCH", "", "", "TỔNG"]
BAN_T12 = [BAN_HEADER,
           ["05/12", "2", "", "", "$20,00", "goblin", "CHƯA TT", "$449,00", "$329", "02/12", "VIA XMDT", "120.000 đ", "25", "3.000.000 đ", "DONE",
            "8.779.000 đ", "2.895.000 đ", "NGÀY", "SỐ TIỀN", "TÌNH TRẠNG", "8.773.000 đ", "-6.000 đ"],
           ["06/12", "4", "", "", "$40,00", "pedri", "CHƯA TT", "", "", "02/12", "VIA XMDT", "90.000 đ", "1", "90.000 đ", "DONE", "", "", "02/12", "90.000 đ", "DONE"],
           ["06/12", "2", "", "", "$20,00", "NIN NIN", "DONE", "", "", "05/12", "MỒI", "57.000 đ", "2", "114.000 đ", "DONE", "", "", "", "174.000 đ", "DONE"],
           ["12/12", "", "3", "", "$15,00", "Tommy", "CHƯA TT", "", "", "12/12", "TKQC", "30.000 đ", "10", "300.000 đ", "DONE", "", "", "12/12", "300.000 đ", "DONE"],
           ["16/12", "2", "", "", "$14,00", "Zed", "CHƯA TT", "", "", "", "", "", "", "0 đ", "", "", "", "16/12", "300.000 đ", "DONE"],
           ["", "", "", "", "$0,00", "", "", "", "", "", "", "", "", "0 đ"],
           ["", "", "", "", "$0,00", "", "", "", "", "", "", "", "", "0 đ"]]
BAN_T9 = [["lung tung"], ["a", "b"]]


class FakeSheet:
    HIDDEN = {"BÁN T11"}

    def __init__(self, tabs):
        self.tabs = tabs

    def list_sheets(self):
        return [{"title": t, "hidden": t in self.HIDDEN} for t in self.tabs] + [{"title": "BÁO CÁO", "hidden": False}]

    def read_grid(self, title):
        assert title not in self.HIDDEN, "tab ẩn không được đọc"
        return {"title": title, "rows": self.tabs[title]}


TABS = lambda: {"INFO VIA": VIA_TAB, "BÁN T12": BAN_T12, "INFO TKQC": TKQC_TAB, "BÁN T11": [["x"]], "BÁN T9": BAN_T9}


@pytest.fixture
def sheet(monkeypatch):
    fake = FakeSheet(TABS())
    monkeypatch.setattr(importer, "build_connector", lambda sid: fake)
    return fake


def test_parser_reads_real_layout_three_blocks_and_row_level_prices():
    parsed = importer.parse_workbook(FakeSheet(TABS()), 2026)
    tabs = {t["title"]: t for t in parsed["tabs"]}
    assert tabs["BÁN T11"]["status"] == "HIDDEN" and "ẩn" in tabs["BÁN T11"]["message"]  # không đọc tab ẩn
    assert tabs["BÁN T9"]["status"] == "UNRECOGNIZED" and tabs["BÁO CÁO"]["status"] == "IGNORED"
    # khối BÁN HÀNG: khách = cột ngay sau THÀNH TIỀN (tiêu đề cột là "Tommy"); đơn giá lấy từ tiêu đề `TKQC\n10$`, `VIA\n5$`
    assert [(s["buyer_name"], s["item_type"], s["quantity"], s["unit_price_usd"], s["payment_status"]) for s in parsed["sales"]] == [
        ("goblin", "TKQC", 2, Decimal("10"), "UNPAID"), ("pedri", "TKQC", 4, Decimal("10"), "UNPAID"), ("NIN NIN", "TKQC", 2, Decimal("10"), "PAID"),
        ("Tommy", "VIA", 3, Decimal("5"), "UNPAID"),
        ("Zed", "TKQC", 2, Decimal("7"), "UNPAID")]  # THÀNH TIỀN $14 / 2 = $7: giá thực của dòng khác tiêu đề
    assert parsed["sales"][0]["sale_date"] == date(2026, 12, 5) and tabs["BÁN T12"]["price_overrides"] == 1
    # khối NHẬP HÀNG: "120.000 đ" -> 120000; dòng trống/`0 đ` bị bỏ qua im lặng
    assert [(p["purchase_date"], p["item_category"], p["unit_price_vnd"], p["quantity"]) for p in parsed["purchases"]] == [
        (date(2026, 12, 2), "VIA XMDT", Decimal(120000), 25), (date(2026, 12, 2), "VIA XMDT", Decimal(90000), 1),
        (date(2026, 12, 5), "MỒI", Decimal(57000), 2), (date(2026, 12, 12), "TKQC", Decimal(30000), 10)]
    # khối NGÂN SÁCH: tiêu đề NGÀY | SỐ TIỀN | TÌNH TRẠNG nằm ngay trong dòng dữ liệu đầu; dòng không ngày bị báo bỏ qua
    assert [(f["entry_date"], f["amount_vnd"], f["status"]) for f in parsed["funds"]] == [
        (date(2026, 12, 2), Decimal(90000), "DONE"), (date(2026, 12, 12), Decimal(300000), "DONE"), (date(2026, 12, 16), Decimal(300000), "DONE")]
    assert tabs["BÁN T12"]["skipped_rows"] == 1 and "ngân sách" in tabs["BÁN T12"]["skipped_samples"][0]["reason"]
    assert tabs["BÁN T12"]["blocks"] == {"sales": 5, "purchases": 4, "funds": 3}
    # INFO VIA: PASS là mật khẩu hotmail, MK là mật khẩu Facebook
    assert [v["fb_uid"] for v in parsed["vias"]] == ["61578045576039", "61578326279333"] and tabs["INFO VIA"]["skipped_rows"] == 2
    via = parsed["vias"][1]
    assert (via["fb_password"], via["email_password"], via["email"], via["backup_email"], via["customer_name"]) == ("pw-1", "hotmailpw1", "v1@hotmail.com", "bk1@x.com", "Tommy")
    # INFO TKQC: cột cờ `v` không có tiêu đề; `act_` được bỏ; ID rác bị bỏ qua
    assert [a["ad_account_id"] for a in parsed["assignments"]] == ["1092620667199200", "2073831243551982", "1154885933762660"] and tabs["INFO TKQC"]["skipped_rows"] == 1
    assert (parsed["assignments"][0]["flag_note"], parsed["assignments"][1]["flag_note"], parsed["assignments"][0]["assigned_date"]) == ("v", None, date(2026, 11, 20))
    assert parsed["assignments"][0]["customer_name"] == "Lock" and parsed["assignments"][0]["status"] == "DIE"


def test_import_preview_suggests_mapping_and_confirm_is_idempotent(ctx, sheet):
    tommy = Customer(name="tommy")
    ctx.db.add(tommy)
    ctx.db.commit()
    prev = call(ctx, "post", "/import/preview", json={"default_year": 2026})
    assert prev.status_code == 200, prev.text
    data = prev.json()
    assert data["spreadsheet_id"] == importer.DEFAULT_SPREADSHEET_ID
    assert data["totals"] == {"vias": 2, "assignments": 3, "sales": 5, "purchases": 4, "funds": 3}
    suggestion = {b["name"]: b["suggestion"] for b in data["buyers"]}
    assert suggestion["Tommy"] == {"action": "CRM", "customer_id": tommy.id, "customer_name": "tommy"}  # khớp tên không phân biệt hoa/thường
    assert suggestion["goblin"] == {"action": "RETAIL"}
    assert ctx.db.scalars(select(MaterialSale)).all() == [] and ctx.db.scalars(select(MaterialVia)).all() == []  # preview không ghi
    customers = ctx.db.scalar(select(func.count()).select_from(Customer))
    unmapped = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": [{"name": "goblin", "action": "RETAIL"}]})
    assert unmapped.status_code == 422 and "chưa được map" in unmapped.json()["detail"]
    assert ctx.db.scalars(select(MaterialSale)).all() == []
    mappings = [{"name": s["name"], "action": s["suggestion"]["action"], "customer_id": s["suggestion"].get("customer_id")} for s in data["buyers"]]
    mappings = [{**m, "action": "IGNORE"} if m["name"] == "goblin" else m for m in mappings]
    first = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings})
    assert first.status_code == 200, first.text
    stats = first.json()["stats"]
    assert stats["vias"]["created"] == 2 and stats["assignments"]["created"] == 3 and stats["sales"] == {"created": 4, "unchanged": 0, "ignored": 1}
    assert stats["purchases"]["created"] == 4 and stats["funds"]["created"] == 3
    count = lambda m: ctx.db.scalar(select(func.count()).select_from(m))
    sizes = lambda: tuple(count(m) for m in (MaterialSale, MaterialVia, MaterialAdAccountAssignment, MaterialPurchase, MaterialFundEntry))
    assert sizes() == (4, 2, 3, 4, 3)
    second = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings}).json()["stats"]
    assert sizes() == (4, 2, 3, 4, 3)  # chạy lại không nhân đôi
    assert second["vias"] == {"created": 0, "updated": 0, "unchanged": 2} and second["sales"]["created"] == 0 and second["purchases"]["created"] == 0 and second["funds"]["created"] == 0
    assert count(Customer) == customers  # khách lẻ vào material_buyers, KHÔNG vào customers
    assert sorted(b.name for b in ctx.db.scalars(select(MaterialBuyer))) == ["Hunter", "Lock", "NIN NIN", "Zed", "pedri"]
    via = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "61578326279333"))
    assert via.customer_id == tommy.id and via.status == "LIVE" and "pw-1" not in (via.fb_password_enc or "") and via.email == "v1@hotmail.com"
    assert svc.decrypt_secret(via.fb_password_enc) == "pw-1" and svc.decrypt_secret(via.email_password_enc) == "hotmailpw1" and svc.decrypt_secret(via.token_enc) == "EAAG1"
    assert ctx.db.scalar(select(MaterialVia.status).where(MaterialVia.fb_uid == "61578045576039")) == "DIE"
    lock5 = ctx.db.scalar(select(MaterialAdAccountAssignment).where(MaterialAdAccountAssignment.ad_account_id == "1092620667199200"))
    assert lock5.flag_note == "v" and lock5.status == "DIE" and lock5.buyer_id is not None and lock5.customer_id is None
    zed = ctx.db.scalar(select(MaterialSale).join(MaterialBuyer, MaterialSale.buyer_id == MaterialBuyer.id).where(MaterialBuyer.name == "Zed"))
    assert (zed.unit_price_usd, zed.total_usd, zed.month_key) == (Decimal("7"), Decimal("14"), "2026-12")
    report = call(ctx, "get", "/report", params={"month": "2026-12"}).json()
    assert report["total_revenue_usd"] == "89.00" and report["paid_revenue_usd"] == "20.00" and report["unpaid_debt_usd"] == "69.00"  # goblin bị bỏ qua
    assert report["total_purchase_vnd"] == "3504000" and report["total_fund_vnd"] == "690000"
    assert "pw-1" not in str([a.detail for a in ctx.db.scalars(select(AuditLog))])


def test_import_updates_changed_via_secret_and_reports_sheet_errors(ctx, sheet, monkeypatch):
    names = ("Tommy", "goblin", "pedri", "NIN NIN", "Zed", "Lock", "Hunter")
    mappings = [{"name": n, "action": "RETAIL"} for n in names]
    call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings})
    VIA_TAB[2][4] = "pw-1-changed"
    try:
        stats = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings}).json()["stats"]
    finally:
        VIA_TAB[2][4] = "pw-1"
    assert stats["vias"]["updated"] == 1
    via = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "61578326279333"))
    ctx.db.refresh(via)
    assert svc.decrypt_secret(via.fb_password_enc) == "pw-1-changed"
    from app.connectors.sheets import SheetsAPIError
    def boom(sid):
        raise SheetsAPIError("quota", status_code=429)
    monkeypatch.setattr(importer, "build_connector", boom)
    assert call(ctx, "post", "/import/preview", json={}).status_code == 502
    assert call(ctx, "post", "/import/preview", json={"spreadsheet_url": "not a url"}).status_code == 422


def test_import_repairs_misaligned_rows_by_fb_uid_and_ad_account_id(ctx, sheet):
    """Bản ghi cũ bị lệch cột (email = mật khẩu, thiếu khách / ID VIA / tên TK) được cập nhật tại chỗ, không tạo trùng."""
    bad_via = MaterialVia(fb_uid="61578326279333", status="LIVE", email="hotmailpw1")
    bad_acc = MaterialAdAccountAssignment(assigned_date=date(2026, 11, 20), ad_account_id="1092620667199200", status="LIVE", source_key="legacy-key")
    ctx.db.add_all([bad_via, bad_acc])
    ctx.db.commit()
    mappings = [{"name": n, "action": "RETAIL"} for n in ("Tommy", "goblin", "pedri", "NIN NIN", "Zed", "Lock", "Hunter")]
    stats = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings}).json()["stats"]
    assert stats["vias"] == {"created": 1, "updated": 1, "unchanged": 0}
    assert stats["assignments"] == {"created": 2, "updated": 1, "unchanged": 0}
    ctx.db.expire_all()
    vias = ctx.db.scalars(select(MaterialVia).where(MaterialVia.fb_uid == "61578326279333")).all()
    assert len(vias) == 1 and vias[0].email == "v1@hotmail.com" and "@" in vias[0].email and vias[0].buyer_id is not None
    accs = ctx.db.scalars(select(MaterialAdAccountAssignment).where(MaterialAdAccountAssignment.ad_account_id == "1092620667199200")).all()
    assert len(accs) == 1 and (accs[0].via_fb_uid, accs[0].account_name) == ("61577378745245", "HT38(+7) LOCK 5 20/11")
    assert accs[0].buyer_id is not None and accs[0].flag_note == "v" and accs[0].status == "DIE" and accs[0].source_key != "legacy-key"
    again = call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings}).json()["stats"]
    assert again["assignments"] == {"created": 0, "updated": 0, "unchanged": 3} and again["vias"]["updated"] == 0


def test_via_email_column_never_takes_a_password(ctx, sheet):
    VIA_TAB[2][6] = "not-an-email"
    try:
        parsed = importer.parse_workbook(FakeSheet(TABS()), 2026)
    finally:
        VIA_TAB[2][6] = "v1@hotmail.com"
    via = [v for v in parsed["vias"] if v["fb_uid"] == "61578326279333"][0]
    assert via["email"] == "" and via["customer_name"] == "Tommy" and via["email_password"] == "hotmailpw1"


def test_import_confirm_rolls_back_on_failure(ctx, sheet, monkeypatch):
    mappings = [{"name": n, "action": "RETAIL"} for n in ("Tommy", "goblin", "pedri", "NIN NIN", "Zed", "Lock", "Hunter")]
    def explode(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(importer.svc, "sale_total", explode)
    with pytest.raises(RuntimeError):
        call(ctx, "post", "/import/confirm", json={"default_year": 2026, "mappings": mappings})
    assert ctx.db.scalars(select(MaterialSale)).all() == [] and ctx.db.scalars(select(MaterialVia)).all() == []


# ---------------------------------------------------------------- Import dàn VIA `|`, Check Live, Xuất hàng
def make_via(ctx, uid, **kw):
    via = MaterialVia(fb_uid=uid, status=kw.pop("status", "LIVE"), **kw)
    ctx.db.add(via)
    ctx.db.commit()
    return via


def test_import_via_text_variants_encrypts_and_upserts_by_fb_uid(ctx):
    text = "\n".join([
        "61500000001|Pw1|JBSWY3DPEHPK3PXP|a1@hotmail.com|MailPw1|bk1@x.com|c_user=61500000001; xs=SECRETXS|EAAGTOKENTOKENTOKEN12345",  # 8 cột
        "61500000002|Pw2|JBSWY3DPEHPK3PXP",  # UID|MK|2FA
        "61500000003|Pw3|JBSWY3DPEHPK3PXP|a3@hotmail.com|MailPw3",  # 5 cột
        "", "# ghi chú", "abc|Pw|2fa", "61500000004", "61500000002|Pw-dup|JBSWY3DPEHPK3PXP",
        "61500000005|Pw5|JBSWY3DPEHPK3PXP|khong-phai-email|MailPw5"])
    res = call(ctx, "post", "/vias/import-text", json={"text": text})
    assert res.status_code == 200, res.text
    out = res.json()
    assert (out["created"], out["updated"], out["unchanged"]) == (4, 0, 0)
    assert [(e["line"], e["reason"][:12]) for e in out["errors"]] == [(6, "UID phải là "), (7, "Dòng cần ít "), (8, "UID 61500000")]
    row = lambda uid: ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == uid))
    v1 = row("61500000001")
    assert v1.email == "a1@hotmail.com" and v1.backup_email == "bk1@x.com" and v1.status == "LIVE"
    assert svc.decrypt_secret(v1.fb_password_enc) == "Pw1" and svc.decrypt_secret(v1.token_enc) == "EAAGTOKENTOKENTOKEN12345"
    assert svc.decrypt_secret(v1.email_password_enc) == "MailPw1" and "SECRETXS" in svc.decrypt_secret(v1.cookie_enc)
    stored = " ".join(filter(None, [v1.fb_password_enc, v1.two_fa_enc, v1.email_password_enc, v1.cookie_enc, v1.token_enc]))
    assert "Pw1" not in stored and "SECRETXS" not in stored and "MailPw1" not in stored
    assert row("61500000005").email is None and "@" in (row("61500000003").email or "")  # email chỉ nhận chuỗi có @
    assert all(p not in res.text for p in ("Pw1", "MailPw1", "SECRETXS", "EAAGTOKEN"))
    again = call(ctx, "post", "/vias/import-text", json={"text": "61500000001|Pw1-new\n61500000002|Pw2|JBSWY3DPEHPK3PXP"}).json()
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 1, 1)  # upsert, không tạo trùng
    assert ctx.db.scalar(select(func.count()).select_from(MaterialVia)) == 4
    ctx.db.expire_all()
    assert svc.decrypt_secret(row("61500000001").fb_password_enc) == "Pw1-new" and row("61500000001").email == "a1@hotmail.com"  # ô trống không xoá
    audit = " ".join(str(a.detail) for a in ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_TEXT_IMPORTED")))
    assert "Pw1" not in audit and "MailPw" not in audit
    assert call(ctx, "post", "/vias/import-text", user=ctx.outsider, json={"text": "61500000009|x"}).status_code == 403
    assert call(ctx, "post", "/vias/import-text", json={"text": "\n".join(f"{61600000000 + i}|p" for i in range(501))}).status_code == 422


class _Seen:
    def __init__(self, handler):
        self.requests, self.handler = [], handler

    def __call__(self, request):
        self.requests.append(request)
        return self.handler(request)


def _transport(monkeypatch, handler):
    import httpx
    seen = _Seen(handler)
    monkeypatch.setattr(svc, "CHECK_TRANSPORT", httpx.MockTransport(seen))
    return seen


def test_check_live_updates_only_known_results_and_keeps_status_on_errors(ctx, monkeypatch):
    import httpx
    live = make_via(ctx, "7001", status="DIE", cookie_enc=svc.encrypt_secret("c_user=7001"), token_enc=svc.encrypt_secret("EAAGSECRET"), fb_password_enc=svc.encrypt_secret("pw"))
    die = make_via(ctx, "7002", status="LIVE")
    timeout = make_via(ctx, "7003", status="LIVE")
    server = make_via(ctx, "7004", status="DIE")

    def handler(request):
        uid = request.url.path.split("/")[1]
        if uid == "7001":
            return httpx.Response(302, headers={"location": "https://scontent.xx.fbcdn.net/v/abc.jpg"})
        if uid == "7002":
            return httpx.Response(302, headers={"location": "https://static.xx.fbcdn.net/rsrc.php/silhouette.png"})
        if uid == "7003":
            raise httpx.ConnectTimeout("timeout")
        return httpx.Response(503)

    seen = _transport(monkeypatch, handler)
    res = call(ctx, "post", "/vias/check-live", json={"via_ids": [live.id, die.id, timeout.id, server.id]})
    assert res.status_code == 200, res.text
    body = res.json()
    assert {k: body[k] for k in ("checked", "live", "die", "unknown")} == {"checked": 4, "live": 1, "die": 1, "unknown": 2}
    ctx.db.expire_all()
    assert [v.status for v in (live, die, timeout, server)] == ["LIVE", "DIE", "LIVE", "DIE"]  # lỗi mạng/5xx giữ nguyên trạng thái cũ
    assert {r["fb_uid"]: r["result"] for r in body["results"]} == {"7001": "LIVE", "7002": "DIE", "7003": "UNKNOWN", "7004": "UNKNOWN"}
    # chỉ gọi URL ảnh công khai theo UID: không cookie/token/mật khẩu/Authorization
    for req in seen.requests:
        assert req.url.host == "graph.facebook.com" and req.url.path.endswith("/picture") and not req.url.query.decode().replace("type=normal", "")
        assert "cookie" not in req.headers and "authorization" not in req.headers and b"SECRET" not in req.content and "EAAG" not in str(req.url)
    assert call(ctx, "post", "/vias/check-live", json={"via_ids": list(range(1, 102))}).status_code == 422
    assert call(ctx, "post", "/vias/check-live", json={"via_ids": [999999]}).status_code == 404


def test_check_live_for_staff_with_permission_only(ctx, monkeypatch):
    import httpx
    _transport(monkeypatch, lambda r: httpx.Response(404))
    other = make_via(ctx, "7102", customer_id=ctx.other.id)
    assert call(ctx, "post", "/vias/check-live", user=ctx.outsider, json={"via_ids": [other.id]}).status_code == 403
    ok = call(ctx, "post", "/vias/check-live", user=ctx.staff, json={"via_ids": [other.id]})
    assert ok.status_code == 200 and ok.json()["die"] == 1


def test_sell_vias_assigns_party_and_creates_one_sale_atomically(ctx):
    a, b, c = make_via(ctx, "8001"), make_via(ctx, "8002"), make_via(ctx, "8003")
    res = call(ctx, "post", "/vias/sell", json={"via_ids": [a.id, b.id, c.id], "sale_date": "2026-12-10", "buyer_name": "Khách Xuất",
                                                  "unit_price_usd": "6.3333", "payment_status": "UNPAID", "note": "gói A"})
    assert res.status_code == 200, res.text
    sales = ctx.db.scalars(select(MaterialSale)).all()
    assert len(sales) == 1
    sale_row = sales[0]
    assert (sale_row.item_type, sale_row.quantity, sale_row.unit_price_usd, sale_row.total_usd, sale_row.payment_status) == ("VIA", 3, Decimal("6.3333"), Decimal("18.9999"), "UNPAID")
    assert "8001" in sale_row.note and "8003" in sale_row.note and sale_row.note.startswith("gói A")
    ctx.db.expire_all()
    buyer = ctx.db.scalar(select(MaterialBuyer).where(MaterialBuyer.name == "Khách Xuất"))
    assert all(v.buyer_id == buyer.id and v.customer_id is None for v in (a, b, c))
    assert sale_row.buyer_id == buyer.id and res.json()["sale"]["total_usd"] == "18.9999"
    assert ctx.db.scalar(select(func.count()).select_from(MaterialBuyer)) == 1  # không tạo Customer
    log = ctx.db.scalar(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_SOLD"))
    assert log.detail["quantity"] == 3 and log.detail["fb_uids"] == ["8001", "8002", "8003"]
    # lỗi → không gán, không tạo đơn
    d = make_via(ctx, "8004")
    bad = call(ctx, "post", "/vias/sell", json={"via_ids": [d.id], "sale_date": "2026-12-10", "unit_price_usd": "5"})  # thiếu khách
    assert bad.status_code == 422
    assert call(ctx, "post", "/vias/sell", json={"via_ids": [d.id, 424242], "sale_date": "2026-12-10", "customer_id": ctx.mine.id, "unit_price_usd": "5"}).status_code == 404
    ctx.db.expire_all()
    assert d.customer_id is None and d.buyer_id is None and ctx.db.scalar(select(func.count()).select_from(MaterialSale)) == 1


def test_sell_vias_staff_with_permission(ctx):
    free = make_via(ctx, "8101")
    theirs = make_via(ctx, "8102", customer_id=ctx.other.id)
    body = {"sale_date": "2026-12-10", "unit_price_usd": "5"}
    assert call(ctx, "post", "/vias/sell", user=ctx.outsider, json={**body, "via_ids": [free.id], "customer_id": ctx.mine.id}).status_code == 403
    ok = call(ctx, "post", "/vias/sell", user=ctx.staff, json={**body, "via_ids": [free.id, theirs.id], "customer_id": ctx.other.id})
    assert ok.status_code == 200, ok.text
    ctx.db.expire_all()
    assert free.customer_id == theirs.customer_id == ctx.other.id
    assert ctx.db.scalars(select(MaterialSale)).one().quantity == 2


# ---------------------------------------------------------------- Xuất .txt & phân quyền Staff
def full_via(ctx, uid, **kw):
    via = MaterialVia(fb_uid=uid, status="LIVE", email=kw.pop("email", "h@hotmail.com"), backup_email=kw.pop("backup_email", "bk@x.com"), **kw)
    svc.apply_via_secrets(via, {"fb_password": "PwSecret1", "two_fa": "JBSWY3DPEHPK3PXP", "email_password": "MailPwSecret",
                                "cookie": "c_user=1;\nxs=COOKIESECRET", "token": "EAAGTOKENSECRET"})
    ctx.db.add(via)
    ctx.db.commit()
    return via


def test_export_txt_full_format_decrypts_in_order_keeps_empty_columns_and_audits_without_secrets(ctx):
    a = full_via(ctx, "9001")
    b = make_via(ctx, "9002")  # chỉ có UID: mọi cột rỗng vẫn đủ 7 dấu |
    c = make_via(ctx, "9003", email="m@hotmail.com", fb_password_enc=svc.encrypt_secret("OnlyPw"))
    res = call(ctx, "post", "/vias/export", json={"via_ids": [a.id, b.id, c.id]})
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "text/plain; charset=utf-8"
    import re
    assert re.fullmatch(r'attachment; filename="via-export-\d{8}-\d{4}\.txt"', res.headers["content-disposition"])
    lines = res.text.splitlines()
    assert lines == ["9001|PwSecret1|JBSWY3DPEHPK3PXP|h@hotmail.com|MailPwSecret|bk@x.com|c_user=1; xs=COOKIESECRET|EAAGTOKENSECRET",
                     "9002|||||||", "9003|OnlyPw||m@hotmail.com||||"]
    assert all(line.count("|") == 7 for line in lines)  # 1 VIA = 1 dòng, đủ 8 cột
    compact = call(ctx, "post", "/vias/export", json={"via_ids": [a.id], "format": "compact"}).text.strip()
    assert compact == "9001|PwSecret1|JBSWY3DPEHPK3PXP|h@hotmail.com|MailPwSecret|bk@x.com"
    logs = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_EXPORTED")).all()
    assert len(logs) == 2 and logs[0].actor == "mat-admin" and logs[0].detail["count"] == 3 and logs[0].detail["via_ids"] == [a.id, b.id, c.id]
    assert "exported_at" in logs[0].detail
    dump = " ".join(str(x.detail) for x in logs)
    assert all(secret not in dump for secret in ("PwSecret1", "JBSWY3DPEHPK3PXP", "MailPwSecret", "COOKIESECRET", "EAAGTOKENSECRET", "OnlyPw"))
    assert call(ctx, "post", "/vias/export", json={"via_ids": [a.id, 424242]}).status_code == 404
    assert call(ctx, "post", "/vias/export", json={"via_ids": []}).status_code == 422


def test_export_for_staff_with_permission_and_403_without(ctx):
    free = full_via(ctx, "9101")
    theirs = full_via(ctx, "9103", customer_id=ctx.other.id)
    assert call(ctx, "post", "/vias/export", user=ctx.staff, json={"via_ids": [free.id, theirs.id]}).status_code == 200
    assert call(ctx, "post", "/vias/export", user=ctx.outsider, json={"via_ids": [free.id]}).status_code == 403
    log = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_EXPORTED")).one()
    assert log.actor == "mat-staff" and "PwSecret1" not in str(log.detail)


def test_staff_access_toggle_is_admin_only_and_audited(ctx):
    listing = call(ctx, "get", "/staff-access").json()
    assert [(u["username"], u["enabled"]) for u in listing] == [("mat-outsider", False), ("mat-staff", True)]  # admin không nằm trong danh sách
    assert call(ctx, "get", "/staff-access", user=ctx.staff).status_code == 403
    assert call(ctx, "put", f"/staff-access/{ctx.staff.id}", user=ctx.staff, json={"enabled": False}).status_code == 403
    off = call(ctx, "put", f"/staff-access/{ctx.staff.id}", json={"enabled": False})
    assert off.status_code == 200 and off.json()["enabled"] is False
    ctx.db.expire_all()
    assert "can_manage_materials" not in (ctx.staff.permissions or [])
    assert [u["enabled"] for u in call(ctx, "get", "/staff-access").json() if u["username"] == "mat-staff"] == [False]
    ctx.staff.permissions = ["can_send_telegram"]
    ctx.db.commit()
    assert call(ctx, "put", f"/staff-access/{ctx.staff.id}", json={"enabled": True}).status_code == 200
    ctx.db.expire_all()
    assert sorted(ctx.staff.permissions) == ["can_manage_materials", "can_send_telegram"]  # giữ quyền khác
    logs = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_STAFF_ACCESS_CHANGED").order_by(AuditLog.id)).all()
    assert [(l.actor, l.detail["before"], l.detail["after"]) for l in logs] == [("mat-admin", True, False), ("mat-admin", False, True)]
    assert call(ctx, "put", "/staff-access/999999", json={"enabled": True}).status_code == 404
    assert call(ctx, "put", f"/staff-access/{ctx.admin.id}", json={"enabled": True}).status_code == 422


# ---------------------------------------------------------------- Staff toàn quyền + Nhật ký (admin-only)
def test_staff_with_permission_full_workflow_and_every_action_is_audited_without_secrets(ctx, monkeypatch):
    import httpx
    _transport(monkeypatch, lambda r: httpx.Response(302, headers={"location": "https://scontent.x/fbcdn.net/a.jpg"}))
    st = ctx.staff
    created = call(ctx, "post", "/vias", user=st, json={"fb_uid": "5551001", "email": "a@x.com", **SECRETS}).json()
    call(ctx, "patch", f"/vias/{created['id']}", user=st, json={"status": "DIE", "cookie": "NEWCOOKIE-SECRET"})
    assert call(ctx, "post", f"/vias/{created['id']}/reveal", user=st).json()["token"] == SECRETS["token"]
    call(ctx, "post", "/vias/import-text", user=st, json={"text": "5551002|ImportPw-SECRET|JBSWY3DPEHPK3PXP"})
    call(ctx, "post", "/vias/check-live", user=st, json={"via_ids": [created["id"]]})
    call(ctx, "post", "/vias/export", user=st, json={"via_ids": [created["id"]]})
    other = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "5551002"))
    call(ctx, "post", "/vias/sell", user=st, json={"via_ids": [other.id], "sale_date": "2026-12-10", "buyer_name": "Khách A", "unit_price_usd": "5"})
    sid = sale(ctx, buyer_name="Khách B").json()["id"]
    call(ctx, "patch", f"/sales/{sid}", user=st, json={"payment_status": "PAID"})
    call(ctx, "delete", f"/sales/{sid}", user=st)
    p = call(ctx, "post", "/purchases", user=st, json={"purchase_date": "2026-12-01", "item_category": "VIA", "unit_price_vnd": "1000", "quantity": 2}).json()
    call(ctx, "delete", f"/purchases/{p['id']}", user=st)
    f = call(ctx, "post", "/fund-entries", user=st, json={"entry_date": "2026-12-01", "amount_vnd": "5000"}).json()
    call(ctx, "delete", f"/fund-entries/{f['id']}", user=st)
    asg = call(ctx, "post", "/assignments", user=st, json={"ad_account_id": "act_8881", "customer_id": ctx.mine.id}).json()
    call(ctx, "patch", f"/assignments/{asg['id']}", user=st, json={"status": "DIE"})
    assert call(ctx, "put", "/settings/rate", user=st, json={"rate": "25500"}).status_code == 200
    assert call(ctx, "get", "/report", user=st).status_code == 200
    actions = {a.action for a in ctx.db.scalars(select(AuditLog)) if a.actor == "mat-staff"}
    assert actions >= {"MATERIAL_VIA_CREATED", "MATERIAL_VIA_UPDATED", "MATERIAL_VIA_REVEALED", "MATERIAL_VIA_TEXT_IMPORTED", "MATERIAL_VIA_CHECK_LIVE",
                       "MATERIAL_VIA_EXPORTED", "MATERIAL_VIA_SOLD", "MATERIAL_SALE_UPDATED", "MATERIAL_SALE_DELETED", "MATERIAL_PURCHASE_CREATED",
                       "MATERIAL_PURCHASE_DELETED", "MATERIAL_FUND_CREATED", "MATERIAL_FUND_DELETED", "MATERIAL_ASSIGNMENT_CREATED",
                       "MATERIAL_ASSIGNMENT_UPDATED", "MATERIAL_RATE_SET"}, actions
    dump = " ".join(str(a.detail) for a in ctx.db.scalars(select(AuditLog)))
    assert all(secret not in dump for secret in [*SECRETS.values(), "NEWCOOKIE-SECRET", "ImportPw-SECRET", "JBSWY3DPEHPK3PXP"])
    upd = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_UPDATED")).one()
    assert upd.detail["changes"]["status"] == {"before": "LIVE", "after": "DIE"} and upd.detail["fb_uid"] == "5551001"
    rate = ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_RATE_SET")).one()
    assert rate.detail["after"] == "25500"
    # Staff có quyền vẫn KHÔNG vào được phân quyền / nhật ký
    assert call(ctx, "get", "/audit-logs", user=st).status_code == 403
    assert call(ctx, "get", "/staff-access", user=st).status_code == 403


def test_audit_logs_endpoint_admin_only_filters_pagination_and_redaction(ctx):
    from datetime import datetime, timezone
    db = ctx.db
    base = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)  # 12:00 giờ VN
    rows = [AuditLog(actor="mat-staff", action="MATERIAL_SALE_CREATED", entity_type="material_sale", entity_id="1", detail={"quantity": 2}, created_at=base),
            AuditLog(actor="mat-admin", action="MATERIAL_VIA_REVEALED", entity_type="material_via", entity_id="7", detail={"fb_uid": "9001", "token": "LEAKED"},
                     created_at=base.replace(day=11)),
            AuditLog(actor="mat-admin", action="STAFF_CRUD", entity_type="staff", entity_id="3", detail={"x": 1}, created_at=base),  # ngoài module
            AuditLog(actor="mat-admin", action="MATERIAL_SALE_CREATED", entity_type="material_sale", entity_id="2", detail={"note": "ghi chú đặc biệt"}, created_at=base.replace(day=12))]
    db.add_all(rows)
    db.commit()
    assert call(ctx, "get", "/audit-logs", user=ctx.staff).status_code == 403 and call(ctx, "get", "/audit-logs", user=ctx.outsider).status_code == 403
    out = call(ctx, "get", "/audit-logs").json()
    assert out["total"] == 3 and [i["entity_id"] for i in out["items"]] == ["2", "7", "1"]  # mới nhất trước, loại log ngoài module
    assert "STAFF_CRUD" not in out["actions"] and out["actors"] == ["mat-admin", "mat-staff"]
    assert "LEAKED" not in str(out) and out["items"][1]["detail"]["token"] == "***"  # che khóa nhạy cảm
    assert out["items"][2]["created_at"].startswith("2026-12-10T05:00")
    assert [i["entity_id"] for i in call(ctx, "get", "/audit-logs", params={"actor": "mat-staff"}).json()["items"]] == ["1"]
    assert call(ctx, "get", "/audit-logs", params={"action": "MATERIAL_VIA_REVEALED"}).json()["total"] == 1
    day = call(ctx, "get", "/audit-logs", params={"from_date": "2026-12-11", "to_date": "2026-12-11"}).json()
    assert [i["entity_id"] for i in day["items"]] == ["7"]
    assert call(ctx, "get", "/audit-logs", params={"q": "đặc biệt"}).json()["total"] == 1
    assert call(ctx, "get", "/audit-logs", params={"q": "9001"}).json()["total"] == 1
    paged = call(ctx, "get", "/audit-logs", params={"page_size": 2, "page": 2}).json()
    assert paged["total"] == 3 and len(paged["items"]) == 1 and paged["page"] == 2
    assert call(ctx, "get", "/audit-logs", params={"page_size": 100}).status_code == 422
    for method in ("post", "put", "patch", "delete"):  # chỉ đọc
        assert getattr(ctx.client, method)("/api/v1/materials/audit-logs", headers=ctx.auth(ctx.admin)).status_code in (404, 405)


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

    for method, path in [("GET", "/sales"), ("POST", "/sales"), ("PATCH", "/sales/3"), ("DELETE", "/sales/3"), ("GET", "/assignments"), ("POST", "/assignments"),
                         ("GET", "/buyers"), ("POST", "/buyers"), ("POST", "/buyers/2/link-customer"), ("GET", "/vias"), ("POST", "/vias"), ("PATCH", "/vias/3"),
                         ("POST", "/vias/3/reveal"), ("POST", "/vias/sell"), ("POST", "/vias/check-live"), ("POST", "/vias/export"), ("POST", "/vias/import-text"), ("POST", "/assignments/import"),
                         ("GET", "/report"), ("GET", "/settings"), ("PUT", "/settings/rate"), ("GET", "/purchases"), ("POST", "/purchases"), ("DELETE", "/fund-entries/2"),
                         ("POST", "/import/preview"), ("POST", "/import/confirm")]:
        assert guard(ctx.staff, f"/api/v1/materials{path}", method) is None, (method, path)
    for method, path in [("GET", "/staff-access"), ("PUT", "/staff-access/3"), ("GET", "/audit-logs")]:  # chỉ OWNER/ADMIN
        with pytest.raises(HTTPException) as exc:
            guard(ctx.staff, f"/api/v1/materials{path}", method)
        assert exc.value.status_code == 403, (method, path)
        assert guard(ctx.admin, f"/api/v1/materials{path}", method) is None
    for method, path in [("GET", "/sales"), ("GET", "/report"), ("POST", "/vias/export"), ("GET", "/audit-logs")]:  # không có quyền → 403 toàn bộ
        with pytest.raises(HTTPException) as exc:
            guard(ctx.outsider, f"/api/v1/materials{path}", method)
        assert exc.value.status_code == 403, (method, path)
    ctx.staff.permissions = ["can_send_telegram"]
    with pytest.raises(HTTPException):
        guard(ctx.staff, "/api/v1/materials/sales")
    assert guard(ctx.admin, "/api/v1/materials/report") is None


# ------------------------------------------------------------------ Import hàng loạt ID TKQC (Tab 4) + TKQC đi kèm VIA (Tab 3)
def _assign(ctx, act):
    ctx.db.expire_all()
    return ctx.db.scalar(select(MaterialAdAccountAssignment).where(MaterialAdAccountAssignment.ad_account_id == act))


def test_import_assignments_formats_defaults_and_errors(ctx):
    ctx.db.add(MaterialVia(fb_uid="61500000001", status="LIVE"))
    ctx.db.commit()
    text = "\n".join([
        "2169582450650033",                                  # chỉ ID
        "act_2169582450650034|Tên TK A",                       # act_ + tên
        "2169582450650035|Tên TK B|61500000001",              # ID|TÊN|VIA có trong kho
        "2169582450650036|61500000002",                       # ID|VIA chưa có trong kho
        "2169582450650037|Tên TK C|61500000001|DIE",          # kèm trạng thái cuối
        "", "# ghi chú",
        "12345", "2169582450650033", "2169582450650038|a|b|c|d", "2169582450650039|Tên|abc1",
    ])
    res = call(ctx, "post", "/assignments/import", json={"raw_text": text, "default_date": "2026-12-01", "customer_id": ctx.mine.id})
    assert res.status_code == 200, res.text
    out = res.json()
    assert (out["created"], out["updated"], out["skipped"]) == (5, 0, 0) and out["via_unmatched"] == 1
    assert [e["line"] for e in out["errors"]] == [8, 9, 10, 11]
    a = _assign(ctx, "2169582450650034")
    assert a.account_name == "Tên TK A" and a.status == "LIVE" and a.customer_id == ctx.mine.id and str(a.assigned_date) == "2026-12-01"
    via = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "61500000001"))
    b = _assign(ctx, "2169582450650035")
    assert b.via_fb_uid == "61500000001" and b.via_id == via.id
    c = _assign(ctx, "2169582450650036")
    assert c.via_fb_uid == "61500000002" and c.via_id is None
    assert _assign(ctx, "2169582450650037").status == "DIE"
    log = ctx.db.scalar(select(AuditLog).where(AuditLog.action == "MATERIAL_ASSIGNMENT_IMPORT"))
    assert log.actor == "mat-admin" and log.detail["stats"]["created"] == 5


def test_import_assignments_upsert_fills_blanks_without_overwriting_party(ctx):
    ctx.db.add(MaterialAdAccountAssignment(ad_account_id="2169582450650040", customer_id=ctx.other.id, status="LIVE"))
    ctx.db.add(MaterialAdAccountAssignment(ad_account_id="2169582450650041", account_name="Giữ tên", via_fb_uid="999991", customer_id=ctx.other.id, status="LIVE"))
    ctx.db.commit()
    text = "2169582450650040|Tên mới|61500000001\n2169582450650041|Tên khác|61500000002\n2169582450650042"
    out = call(ctx, "post", "/assignments/import", json={"raw_text": text, "customer_id": ctx.mine.id, "default_status": "DIE"}).json()
    assert (out["created"], out["updated"], out["skipped"]) == (1, 1, 1)
    first, second = _assign(ctx, "2169582450650040"), _assign(ctx, "2169582450650041")
    assert first.account_name == "Tên mới" and first.via_fb_uid == "61500000001" and first.customer_id == ctx.other.id  # khách cũ giữ nguyên
    assert second.account_name == "Giữ tên" and second.via_fb_uid == "999991" and second.customer_id == ctx.other.id and second.status == "LIVE"
    assert _assign(ctx, "2169582450650042").status == "DIE" and _assign(ctx, "2169582450650042").customer_id == ctx.mine.id
    again = call(ctx, "post", "/assignments/import", json={"raw_text": "2169582450650042"}).json()
    assert (again["created"], again["updated"], again["skipped"]) == (0, 0, 1)  # idempotent
    assert ctx.db.scalar(select(func.count()).select_from(MaterialAdAccountAssignment)) == 3


def test_import_assignments_unassigned_by_default_and_validation(ctx):
    assert call(ctx, "post", "/assignments/import", json={"raw_text": "2169582450650050"}).status_code == 200
    row = _assign(ctx, "2169582450650050")
    assert row.customer_id is None and row.buyer_id is None and row.status == "LIVE" and row.assigned_date is not None
    assert call(ctx, "post", "/assignments/import", json={"raw_text": "x", "default_status": "OK"}).status_code == 422
    assert call(ctx, "post", "/assignments/import", json={"raw_text": "x", "customer_id": 999999}).status_code == 404
    assert call(ctx, "post", "/assignments/import", json={"raw_text": "x", "customer_id": ctx.mine.id, "buyer_id": 1}).status_code == 422
    assert call(ctx, "post", "/assignments/import", json={"raw_text": "\n".join(f"{2169582450660000 + i}" for i in range(501))}).status_code == 422
    assert call(ctx, "post", "/assignments/import", json={"raw_text": ""}).status_code == 422


def test_import_assignments_permissions(ctx):
    body = {"raw_text": "2169582450650060"}
    assert call(ctx, "post", "/assignments/import", user=ctx.staff, json=body).status_code == 200
    assert call(ctx, "post", "/assignments/import", user=ctx.outsider, json={"raw_text": "2169582450650061"}).status_code == 403
    assert _assign(ctx, "2169582450650061") is None
    audit = ctx.db.scalar(select(AuditLog).where(AuditLog.action == "MATERIAL_ASSIGNMENT_IMPORT"))
    assert audit.actor == "mat-staff"


def test_import_via_with_trailing_ad_accounts_creates_assignments(ctx):
    cust = ctx.mine.id
    text = "\n".join([
        "61500000001|Pw1|JBSWY3DPEHPK3PXP|a1@hotmail.com|MailPw1|bk1@x.com|c_user=1; xs=SECRETXS|EAAGTOKENTOKENTOKEN12345|2169582450650101",  # 9 cột + TKQC
        "61500000002|Pw2|JBSWY3DPEHPK3PXP|act_2169582450650102,2169582450650103",                                                           # nhiều ID
        "61500000003|Pw3|JBSWY3DPEHPK3PXP",                                                                                                  # định dạng cũ, không TKQC
    ])
    out = call(ctx, "post", "/vias/import-text", json={"text": text}).json()
    assert (out["created"], out["assignments_created"], out["assignments_updated"], out["errors"]) == (3, 3, 0, [])
    v1 = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "61500000001"))
    a1 = _assign(ctx, "2169582450650101")
    assert a1.via_fb_uid == "61500000001" and a1.via_id == v1.id and a1.status == "LIVE" and a1.customer_id is None
    assert svc.decrypt_secret(v1.token_enc) == "EAAGTOKENTOKENTOKEN12345" and v1.email == "a1@hotmail.com"  # TKQC không làm lệch cột VIA
    v2 = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "61500000002"))
    assert v2.two_fa_enc and v2.email is None  # email trong dòng không bị lẫn với ID TKQC
    assert {_assign(ctx, i).via_id for i in ("2169582450650102", "2169582450650103")} == {v2.id}
    assert ctx.db.scalar(select(func.count()).select_from(MaterialAdAccountAssignment)) == 3
    # VIA đã gắn khách + DIE → TKQC thừa hưởng; chạy lại thì idempotent
    v2.customer_id, v2.status = cust, "DIE"
    ctx.db.commit()
    out2 = call(ctx, "post", "/vias/import-text", json={"text": "61500000002|Pw2|JBSWY3DPEHPK3PXP|2169582450650104,2169582450650102"}).json()
    assert (out2["assignments_created"], out2["assignments_updated"]) == (1, 1)  # 102 đã có, chỉ bổ sung khách còn trống
    assert _assign(ctx, "2169582450650102").customer_id == cust
    a4 = _assign(ctx, "2169582450650104")
    assert a4.customer_id == cust and a4.status == "DIE" and a4.via_id == v2.id
    log = " ".join(str(a.detail) for a in ctx.db.scalars(select(AuditLog).where(AuditLog.action == "MATERIAL_VIA_TEXT_IMPORTED")))
    assert "assignments_created" in log and all(p not in log for p in ("Pw1", "MailPw1", "SECRETXS", "EAAGTOKEN"))


def test_import_via_with_side_ad_accounts_box_and_existing_assignment(ctx):
    ctx.db.add(MaterialAdAccountAssignment(ad_account_id="2169582450650201", customer_id=ctx.other.id, status="LIVE"))
    ctx.db.commit()
    text = "61500000011|Pw1\n\n61500000013|Pw3|JBSWY3DPEHPK3PXP"
    side = "2169582450650201, 2169582450650202\n\nact_2169582450650203\n2169582450650204\n"
    out = call(ctx, "post", "/vias/import-text", json={"text": text, "ad_accounts_text": side}).json()
    assert (out["created"], out["assignments_created"], out["assignments_updated"]) == (2, 2, 1)
    assert [e["line"] for e in out["errors"]] == [4] and "không có dòng VIA" in out["errors"][0]["reason"]
    v1 = ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "61500000011"))
    existing = _assign(ctx, "2169582450650201")
    assert existing.via_id == v1.id and existing.customer_id == ctx.other.id  # bổ sung VIA, không đổi khách
    bad = call(ctx, "post", "/vias/import-text", json={"text": "61500000014|Pw", "ad_accounts_text": "123, abc"}).json()
    assert bad["assignments_created"] == 0 and "không hợp lệ" in bad["errors"][0]["reason"]


def test_import_via_ad_accounts_rolls_back_on_failure(ctx, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("fail")
    monkeypatch.setattr(svc, "upsert_assignment", boom)
    with pytest.raises(RuntimeError):
        svc.import_via_text(ctx.db, "61500000021|Pw|JBSWY3DPEHPK3PXP|2169582450650301", actor="x")
    ctx.db.rollback()
    assert ctx.db.scalar(select(MaterialVia).where(MaterialVia.fb_uid == "61500000021")) is None
