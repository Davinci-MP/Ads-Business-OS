"""Gộp TKQC từ /me/adaccounts + owned_ad_accounts + client_ad_accounts: khử trùng, phân trang, đánh dấu quyền VIA."""

import itertools

import httpx
from sqlalchemy import select

from app.models.via import SyncedAdAccount, ViaProfile
from app.services.bm_account_merge import BmAccountSource, employee_warnings, merge_accounts
from app.services.meta_scan import parse_account, scan_via
from app.services.via_manager import encrypt_via_credentials

_seq = itertools.count(1)


def _acc(act_id, **kw):
    return parse_account({"account_id": act_id, "name": f"TK {act_id}", "account_status": 1, "currency": "USD", **kw})


def test_merge_khu_trung_owner_client_va_danh_dau_chua_gan_quyen():
    personal = [_acc("1", business={"id": "900", "name": "BM A"}), _acc("2")]
    src_a = BmAccountSource("900", "BM A", owned=[_acc("1"), _acc("3")], client=[_acc("4")])
    src_b = BmAccountSource("901", "BM B", owned=[_acc("4")], client=[_acc("3"), _acc("1")])
    out = {a["act_id"]: a for a in merge_accounts(personal, [src_a, src_b])}
    assert sorted(out) == ["1", "2", "3", "4"]  # khử trùng
    assert out["1"]["owner_bm_id"] == "900" and out["1"]["client_bm_id"] == "901"
    assert out["3"]["owner_bm_id"] == "900" and out["3"]["client_bm_id"] == "901"
    assert out["4"]["owner_bm_id"] == "901" and out["4"]["client_bm_id"] == "900"
    assert out["2"]["owner_bm_id"] is None and out["2"]["account_type"] == "PERSONAL"
    # có trong /me/adaccounts → đã gắn quyền; chỉ thấy qua BM → chưa
    assert (out["1"]["via_has_access"], out["2"]["via_has_access"]) == (True, True)
    assert (out["3"]["via_has_access"], out["4"]["via_has_access"]) == (False, False)
    assert out["3"]["bm_id"] == "900" and out["3"]["account_type"] == "BM"


def test_merge_cung_bm_vua_owned_vua_client_khong_tinh_client_va_me_loi_thi_none():
    src = BmAccountSource("900", "BM A", owned=[_acc("7")], client=[_acc("7")])
    out = merge_accounts([], [src], personal_ok=False)[0]
    assert out["owner_bm_id"] == "900" and out["client_bm_id"] is None
    assert out["via_has_access"] is None  # không xác minh được → không khẳng định


def test_employee_warning_khi_khong_doc_duoc_owned_client():
    msgs = employee_warnings([BmAccountSource("900", owned_ok=False), BmAccountSource("901")])
    assert len(msgs) == 1 and "Employee" in msgs[0] and "900" in msgs[0] and "owned_ad_accounts" in msgs[0]


def _via(db):
    n = next(_seq)
    via = ViaProfile(uid=f"67000000{n:04d}", profile_name=f"merge {n}", profile_dir=f"profiles/merge{n}", user_agent="UA",
                     encrypted_credentials=encrypt_via_credentials({"access_token": f"EAAQmerge{n}"}), token_status="ACTIVE")
    db.add(via)
    db.commit()
    return via


def test_scan_follow_paging_owned_client_va_luu_quan_he_bm(db):
    via = _via(db)
    base = "https://graph.facebook.com/v99.0"

    def row(i, **kw):
        return {"account_id": str(i), "name": f"T{i}", "account_status": 1, "currency": "USD", **kw}

    def handler(req: httpx.Request) -> httpx.Response:
        p, q = req.url.path, dict(req.url.params)
        if p.endswith("/me/adaccounts"):
            return httpx.Response(200, json={"data": [row(10)]})
        if p.endswith("/me/businesses"):
            return httpx.Response(200, json={"data": [{"id": "700", "name": "BM Seven"}]})
        if p.endswith("/700/owned_ad_accounts"):
            if q.get("after") == "p2":  # trang 2: có 1 TK trùng với trang 1 + me
                return httpx.Response(200, json={"data": [row(12), row(10)]})
            return httpx.Response(200, json={"data": [row(11)], "paging": {"next": f"{base}/700/owned_ad_accounts?after=p2"}})
        if p.endswith("/700/client_ad_accounts"):
            return httpx.Response(200, json={"data": [row(13)]})
        if p.endswith("/me/accounts"):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404, json={"error": {"message": "unexpected " + p}})

    res = scan_via(db, via, transport=httpx.MockTransport(handler))
    assert res["ok"], res
    rows = {r.act_id: r for r in db.scalars(select(SyncedAdAccount).where(SyncedAdAccount.via_profile_id == via.id))}
    assert sorted(rows) == ["10", "11", "12", "13"]  # đủ trang 2, khử trùng 10
    assert rows["10"].via_has_access is True and rows["10"].owner_bm_id == "700"
    assert rows["11"].via_has_access is False and rows["11"].owner_bm_id == "700"
    assert rows["12"].via_has_access is False and rows["12"].linked_bm_id is None
    assert rows["13"].via_has_access is False and rows["13"].linked_bm_id == "700" and rows["13"].owner_bm_id is None
    assert rows["13"].bm_id == "700" and rows["13"].account_type == "BM"
