"""Gộp request đọc Google Sheets theo workbook, retry/pacing quota và cache dashboard (D-093)."""
import re
from collections import Counter

import httpx
import pytest

from app.connectors import sheets
from app.services import customer_sheets, dashboard_customer_finance
from app.services.dashboard_customer_finance import customer_finance
from test_dashboard_customer_finance import NOV, add_customer
from test_dashboard_customer_finance import ctx as finance_ctx  # noqa: F401
from test_sheets_reconcile_batch import BASE, connector, customer, fake_clock, post
from test_sheets_reconcile_batch import ctx as recon_ctx  # noqa: F401
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

BOOK = "TEAM_FILE_1234567890"


def names(count):
    return [f"ZED{i:02d}" for i in range(count)]


class Google:
    """Google giả: ghi lại MỌI request ra ngoài, phân loại để khẳng định số request thật."""

    def __init__(self, monkeypatch, titles, *, grid_status=None, multi_status=None):
        self.titles = titles
        self.calls = []  # (kind, url, ranges)
        self.grid_status = grid_status      # ép mọi request lưới ô trả mã này
        self.multi_status = multi_status    # ép request lưới ô gộp (>1 range) trả mã này
        monkeypatch.setattr(sheets.httpx, "get", self.get)
        monkeypatch.setattr("app.services.sheets_report._build_customer_report", lambda meta, detail, **kw: {
            "sheet_id": meta["sheet_id"], "tab_source_totals": {"spend_vnd": {"value": str(detail["rows"][0][0])}},
        })

    def get(self, url, *, params, **kwargs):
        items = list(params.items()) if isinstance(params, dict) else list(params)
        ranges = tuple(value for key, value in items if key == "ranges")
        if "/values" in url:
            self.calls.append(("values", url, ranges))
            return httpx.Response(200, json={})
        if not ranges:
            self.calls.append(("metadata", url, ()))
            return httpx.Response(200, json={"sheets": [
                {"properties": {"sheetId": i + 1, "title": t}} for i, t in enumerate(self.titles)]})
        kind = "grid-multi" if len(ranges) > 1 else "grid-single"
        self.calls.append((kind, url, ranges))
        status = self.grid_status or (self.multi_status if len(ranges) > 1 else None)
        if status:
            return httpx.Response(status, json={"error": {"message": "private-must-not-escape"}})

        def sheet(title):
            return {"properties": {"title": title}, "data": [{"rowData": [
                {"values": [{"effectiveValue": {"numberValue": 1000 + self.titles.index(title)}}]}]}]}

        return httpx.Response(200, json={"sheets": [sheet(r) for r in ranges]})

    def kinds(self):
        return Counter(kind for kind, _, _ in self.calls)


def test_five_customers_in_one_workbook_cost_one_metadata_and_one_grid_request(recon_ctx, monkeypatch):
    w = recon_ctx
    members = names(5)
    created = [customer(w, name, gid=i + 1) for i, name in enumerate(members)]
    google = Google(monkeypatch, [f"{name} T12" for name in members])

    assert post(w)["total_customers"] == 5
    # Đúng yêu cầu: 1 lần spreadsheets.get (metadata) + 1 lần gộp mọi tab; KHÔNG có values.get / values:batchGet / đọc lẻ.
    assert google.kinds() == Counter({"metadata": 1, "grid-multi": 1})
    assert not any("/values" in url for _, url, _ in google.calls)
    assert {r for kind, _, ranges in google.calls if kind == "grid-multi" for r in ranges} == {f"{n} T12" for n in members}
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert [rows[c.id]["sheet_spend_vnd"] for c in created] == [str(1000 + i) for i in range(5)]


def test_many_customers_are_chunked_not_sent_one_by_one(recon_ctx, monkeypatch):
    w = recon_ctx
    members = names(23)
    created = [customer(w, name, gid=i + 1) for i, name in enumerate(members)]
    google = Google(monkeypatch, [f"{name} T12" for name in members])

    post(w)
    sizes = [len(ranges) for kind, _, ranges in google.calls if kind == "grid-multi"]
    assert sizes == [sheets.DETAIL_PREFETCH_CHUNK, sheets.DETAIL_PREFETCH_CHUNK, 3]
    assert google.kinds() == Counter({"metadata": 1, "grid-multi": 3})  # 4 request thay vì 24
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert [rows[c.id]["sheet_spend_vnd"] for c in created] == [str(1000 + i) for i in range(23)]


def test_quota_error_on_the_grouped_request_is_shared_and_never_retried_per_tab(recon_ctx, monkeypatch):
    w = recon_ctx
    members = names(4)
    for i, name in enumerate(members):
        customer(w, name, gid=i + 1)
    google = Google(monkeypatch, [f"{name} T12" for name in members], grid_status=429)

    body = post(w)
    # 6 lần thử cho request gộp (backoff), sau đó mọi tab dùng chung lỗi: không bắn thêm request đọc lẻ nào.
    assert google.kinds() == Counter({"metadata": 1, "grid-multi": 6})
    assert body["no_data_count"] == 4 and len(body["problems"]) == 4
    for problem in body["problems"]:
        assert "429" in problem["reason"] and "quota" in problem["reason"]
        assert "private-must-not-escape" not in problem["reason"]


def test_a_bad_grouped_request_falls_back_to_isolated_single_tab_reads(recon_ctx, monkeypatch):
    w = recon_ctx
    members = names(3)
    created = [customer(w, name, gid=i + 1) for i, name in enumerate(members)]
    google = Google(monkeypatch, [f"{name} T12" for name in members], multi_status=400)

    post(w)
    # Request gộp bị từ chối (400) không được làm mất dữ liệu của các tab còn lại: mỗi tab tự đọc lẻ.
    assert google.kinds() == Counter({"metadata": 1, "grid-multi": 1, "grid-single": 3})
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert [rows[c.id]["sheet_spend_vnd"] for c in created] == [str(1000 + i) for i in range(3)]


def _full_sheet(title, sheet_id):
    return {
        "properties": {"title": title, "sheetId": sheet_id, "gridProperties": {"rowCount": 3, "columnCount": 14}},
        "data": [{"startRow": 0, "startColumn": 0, "rowData": [
            {"values": [
                {"effectiveValue": {"stringValue": "Ngày"}, "formattedValue": "Ngày", "note": "ghi chú",
                 "effectiveFormat": {"backgroundColor": {"red": 1, "green": 0.5}}},
                {"effectiveValue": {"numberValue": 46000}, "userEnteredValue": {"formulaValue": "=A1+1"},
                 "formattedValue": "12/12/2026",
                 "effectiveFormat": {"numberFormat": {"type": "DATE", "pattern": "dd/mm/yyyy"}}},
                {"effectiveValue": {"numberValue": 1.25}},
            ] + [{"effectiveValue": {"numberValue": n}} for n in range(11)]},
            {"values": [{"effectiveValue": {"numberValue": 12.5}}, {"effectiveValue": {"boolValue": True}}]},
        ]}],
        "merges": [{"startRowIndex": 0, "endRowIndex": 2, "startColumnIndex": 0, "endColumnIndex": 1},
                   {"startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 13, "endColumnIndex": 14}],
    }


def test_grouped_read_returns_exactly_the_same_detail_as_single_reads_including_format_and_formulas(monkeypatch):
    """Lý do KHÔNG dùng values:batchGet: builder cần công thức, định dạng DATE, màu, ghi chú và merge."""
    tabs = {"Alpha T12": 1, "Pedri": 2}  # "Pedri" là tab bị giới hạn cột A:L

    def get(url, *, params, **kwargs):
        items = list(params.items()) if isinstance(params, dict) else list(params)
        ranges = [value for key, value in items if key == "ranges"]
        titles = [re.sub(r"^'(.*)'!A:L$", r"\1", r) for r in ranges]
        return httpx.Response(200, json={"properties": {"locale": "vi_VN"},
                                         "sheets": [_full_sheet(t, tabs[t]) for t in titles]})

    monkeypatch.setattr(sheets.httpx, "get", get)
    single = {title: connector().read_sheet_detail(title) for title in tabs}
    with sheets.sheets_read_batch():
        batched_connector = connector()
        assert batched_connector.prefetch_sheet_details(list(tabs)) == 2
        monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: pytest.fail("đọc lại từ mạng dù đã nạp trước"))
        batched = {title: batched_connector.read_sheet_detail(title) for title in tabs}

    assert batched == single
    alpha = batched["Alpha T12"]
    assert alpha["locale"] == "vi_VN" and alpha["merges"] and alpha["cells"][0][1]["formula"] == "=A1+1"
    assert alpha["cells"][0][1]["nf_type"] == "DATE" and alpha["cells"][0][0]["note"] == "ghi chú"
    assert batched["Pedri"]["read_scope"] == "A:L" and all(len(row) <= 12 for row in batched["Pedri"]["rows"])


def test_prefetch_without_a_read_batch_does_nothing(monkeypatch):
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: pytest.fail("không được gọi mạng"))
    assert connector().prefetch_sheet_details(["Alpha T12"]) == 0


def test_pacing_spaces_consecutive_requests(monkeypatch):
    _, sleeps = fake_clock(monkeypatch)
    sheets._GATE.reset(min_interval=0.5)
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: httpx.Response(200, json={}))
    for path in ("/a", "/b", "/c"):
        connector()._api_get(path, {})
    assert sleeps == [0.5, 0.5]  # request đầu đi ngay, hai request sau mỗi cái cách nhau 0.5s


def test_cooldown_after_a_429_makes_other_callers_wait_instead_of_piling_on(monkeypatch):
    _, sleeps = fake_clock(monkeypatch)
    statuses = iter([429, 200])

    def get(*a, **kw):
        status = next(statuses)
        return httpx.Response(status, headers={"Retry-After": "30"} if status == 429 else {}, json={})

    monkeypatch.setattr(sheets.httpx, "get", get)
    with pytest.raises(sheets.SheetsAPIError, match="429.*quota"):
        connector(deadline=1.0)._api_get("/first", {})  # hết deadline nên bỏ cuộc, nhưng đã báo cooldown 30s
    assert sleeps == []
    connector()._api_get("/second", {})  # luồng khác (deadline mặc định) phải chờ hết cooldown rồi mới gửi
    assert sleeps == [30.0]


def test_dashboard_finance_does_not_reread_sheets_on_every_refresh(finance_ctx):
    w = finance_ctx
    ok, _ = add_customer(w, "CACHE OK", period="2026-11")
    broken, _ = add_customer(w, "CACHE BROKEN", balance=None, meta=None)  # Sheet không đọc được

    def tiles():
        return {key: value for key, value in customer_finance(w.db, *NOV).items() if key != "generated_at"}

    first = tiles()
    assert sorted(w.reads) == sorted([ok.id, broken.id])
    for _ in range(3):  # F5 liên tục: không đọc lại cả kết quả tốt lẫn lỗi trong thời gian TTL
        assert tiles() == first
    assert len(w.reads) == 2

    ok.public_sheet_url = "https://docs.google.com/spreadsheets/d/ANOTHER_FILE_1234567890/edit#gid=1"
    w.db.commit()
    customer_finance(w.db, *NOV)
    assert len(w.reads) == 3 and w.reads[-1] == ok.id  # đổi link ⇒ khóa cache khác ⇒ đọc lại đúng khách đó

    for key, (_, tab) in list(dashboard_customer_finance._DIRECT_CACHE.items()):
        dashboard_customer_finance._DIRECT_CACHE[key] = (0.0, tab)  # giả lập hết hạn
    customer_finance(w.db, *NOV)
    assert len(w.reads) == 5


def test_dashboard_finance_only_caches_reads_that_finished_in_time(finance_ctx, monkeypatch):
    w = finance_ctx
    add_customer(w, "SLOW", period="2026-11")
    monkeypatch.setattr(dashboard_customer_finance, "SHEET_DEADLINE_SECONDS", 0)
    customer_finance(w.db, *NOV)
    # Chưa chắc luồng đọc đã xong trước deadline: kết quả không được ghi cache như "đọc lỗi".
    for key, (_, tab) in dashboard_customer_finance._DIRECT_CACHE.items():
        assert tab is not None


def test_prefetch_skips_customers_without_a_valid_sheet_link_and_never_raises(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: pytest.fail("không có link hợp lệ thì không gọi mạng"))
    targets = [SimpleNamespace(id=1, name="A", public_sheet_url="", sheet_url="", sheet_tab_name=None),
               SimpleNamespace(id=2, name="B", public_sheet_url="không phải link", sheet_url="", sheet_tab_name=None)]
    with sheets.sheets_read_batch():
        assert customer_sheets.prefetch_direct_sheet_tabs(targets, period="2026-12") == {"workbooks": 0, "tabs": 0}


def test_internal_sheet_tabs_are_prefetched_in_the_grouped_request(recon_ctx, monkeypatch):
    """PR #71: Sheet Nội bộ là nguồn độc lập; nguồn này cũng phải đi bằng request gộp, không đọc lẻ từng khách."""
    w = recon_ctx
    members = names(3)
    internal_book = "INTERNAL_FILE_1234567890"
    created = [customer(w, name, gid=i + 1) for i, name in enumerate(members)]
    for i, row in enumerate(created):
        row.internal_sheet_url = f"https://docs.google.com/spreadsheets/d/{internal_book}/edit#gid={i + 1}"
        row.internal_sheet_tab_name = f"{members[i]} T12"
    w.db.commit()
    google = Google(monkeypatch, [f"{n} T12" for n in members])

    def get(url, *, params, **kwargs):
        response = google.get(url, params=params, **kwargs)
        if internal_book not in url or not google.calls[-1][2]:
            return response
        body = response.json()  # file nội bộ trả số khác file khách để chứng minh không đọc chéo
        for sheet in body["sheets"]:
            sheet["data"][0]["rowData"][0]["values"][0]["effectiveValue"]["numberValue"] += 5000
        return httpx.Response(200, json=body)

    monkeypatch.setattr(sheets.httpx, "get", get)
    post(w)
    assert google.kinds() == Counter({"metadata": 2, "grid-multi": 2})  # mỗi file 1 metadata + 1 gộp, 0 đọc lẻ
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert [rows[c.id]["sheet_spend_vnd"] for c in created] == ["1000", "1001", "1002"]
    assert [rows[c.id]["internal_sheet_spend_vnd"] for c in created] == ["6000", "6001", "6002"]
