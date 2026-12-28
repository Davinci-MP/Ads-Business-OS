"""D-133 giai đoạn 1: xem trước đồng bộ chi tiêu ngày Sheet khách → Sheet nội bộ. Chỉ đọc, chỉ A:F."""
import json
from datetime import date, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import event

from app.connectors import sheets
from app.connectors.sheets import MockSheetsConnector, SheetsAPIError
from app.models import Customer, SyncedAdAccount
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.services import customer_sheet_sync_preview as service
from tests.test_staff_dashboard_rbac import headers, workspace  # noqa: F401 (fixture)

REAL_CONNECTOR = sheets.GoogleSheetsConnector  # bản thật, trước khi fixture thay bằng workbook giả
INTERNAL = "INTERNALSHEETabcdefghijklmnopqrstuvwxyz"
A1, A2, A3 = "1486676398495855", "4323953151199610", "1786529222384328"
DATE = {"type": "DATE", "pattern": "d/m"}


def serial(day):
    return {"value": (date(2026, 12, day) - date(1899, 12, 30)).days, "nf": DATE, "formatted": f"{day}/12"}


def broken(formula="=X1", text="#VALUE!"):
    return {"value": None, "formula": formula, "formatted": text}


def row(n, day, act, vnd, *, usd=None, label="VND", right=()):
    """Dòng thật: A ngày, B loại tiền, C ID, E USD, F VND, G/H công thức; J:O là dữ liệu tiền nhận và phí cấp TKQC."""
    fee = {"value": 111222, "formula": f"=F{n}*5%"}
    total = {"value": 333444, "formula": f"=F{n}+G{n}"}
    return [serial(day) if isinstance(day, int) else day, label, act, None, usd, vnd, fee, total, None, *right]


def tab(rows, *, extra_header=("TT", "ID TK", "Phí Cấp TKQC")):
    return [["KH", None, None, None, None, {"value": 987654321, "formula": "=SUM(F4:F)"}, None, None, "T11/2026", 555666777, None, None],
            [None] * 10 + ["NS NHẬN", "CÒN"],
            ["NGÀY", "TÊN TK", "ID TK", "Tiêu", "USD", "VND", "Phí 5%", "Tổng", None, "USDT", None, "Tỉ giá", *extra_header],
            *rows]


SEPARATOR = [None] * 9 + [2000, {"value": 52360000, "formula": "=J5*L5"}, 26180, "Đã nhận", "1242343446345099", 6488000]


def merge(first, last, columns=1):
    return {"start_row": first - 1, "end_row": last, "start_col": 0, "end_col": columns}


class Book(MockSheetsConnector):
    def __init__(self, tabs, merges=None, hidden=(), fail=None):
        super().__init__(workbook=tabs, merges=merges)
        self.hidden, self.fail = hidden, fail

    def list_sheets(self):
        if self.fail:
            raise self.fail
        return [{**meta, "hidden": meta["title"] in self.hidden} for meta in super().list_sheets()]


@pytest.fixture
def world(workspace, monkeypatch):  # noqa: F811
    books = {}
    monkeypatch.setattr("app.connectors.sheets.GoogleSheetsConnector", lambda spreadsheet_id=None, **_: books[spreadsheet_id])
    source = SheetReportSource(period="2026-12", spreadsheet_id=INTERNAL, name="T12", mapping_version="v1", mapping_config={})
    workspace.db.add(source)
    workspace.db.commit()
    workspace.source, workspace.books = source, books
    return workspace


def setup(w, customer_rows, internal_rows, *, customer=0, public_merges=None, internal_merges=None, **internal):
    c = w.customers[customer]
    c.name = "NIKA"
    c.public_sheet_url = f"https://docs.google.com/spreadsheets/d/PUBLIC{c.id}abcdefghijklmnopqrstuvwxyz/edit"
    w.books[f"PUBLIC{c.id}abcdefghijklmnopqrstuvwxyz"] = Book({"NIKA T12": tab(customer_rows)}, {"NIKA T12": public_merges or []})
    # Tên tab nội bộ cố ý khác hẳn tên khách: chỉ được ghép qua liên kết.
    w.books[INTERNAL] = Book({"KHO 7": tab(internal_rows, extra_header=())}, {"KHO 7": internal_merges or []}, **internal)
    w.db.add(SheetReportCustomerLink(source_id=w.source.id, sheet_id=0, source_title="KHO 7", customer_id=c.id))
    w.db.commit()
    return c


def preview(w, day=11, **body):
    body = {"date_from": f"2026-12-{day}", "date_to": f"2026-12-{day}", **body}
    response = w.client.post(f"/api/v1/sheet-report-sources/{w.source.id}/sync-from-customer-sheets/preview", json=body, headers=headers(w.owner))
    assert response.status_code == 200, response.text
    return response.json()


def only(result):
    assert len(result["items"]) == 1, result["items"]
    return result["items"][0]


def test_matched_add_conflict_with_merged_dates_and_side_block(world):
    customer = setup(
        world,
        [row(4, 10, A1, 1003259), SEPARATOR,
         row(6, 11, A1, 578707, right=(1000, None, 26220, "Đã nhận", "1435731833621785", 6285000)),
         row(7, None, f" act_{A2} ", {"value": Decimal("99064.4"), "formula": "=1+1"}), row(8, None, A3, 99495)],
        [row(4, 10, A1, 1), SEPARATOR[:12], row(6, 11, A1, 578707), row(7, None, A2, 90000)],
        public_merges=[merge(5, 5, 8), merge(6, 8)], internal_merges=[merge(5, 5, 8), merge(6, 7)],
    )
    world.db.add(SyncedAdAccount(act_id=A3, via_profile_id=world.accounts[0].via_profile_id, name="Shop A3", currency="VND"))
    world.db.commit()
    result = preview(world)
    assert result["dry_run"] is True
    assert result["summary"] == {"customers_checked": 1, "add": 1, "conflict": 1, "matched": 1, "skipped_error": 0, "internal_only": 0}
    items = {item["status"]: item for item in result["items"]}
    assert items["MATCHED"]["ad_account_id"] == A1 and items["MATCHED"]["default_selected"] is False
    conflict = items["CONFLICT"]
    assert conflict["default_selected"] is False
    assert (conflict["ad_account_id"], conflict["customer_vnd"], conflict["internal_vnd"], conflict["diff_vnd"]) == (A2, "99064", "90000", "9064")
    add = items["ADD"]
    assert add["default_selected"] is True and add["warning"] is None and add["internal_vnd"] is None and add["diff_vnd"] is None
    assert (add["customer_id"], add["name"], add["internal_tab_title"], add["date"], add["account_name"], add["customer_vnd"]) == (
        customer.id, "NIKA", "KHO 7", "2026-12-11", "Shop A3", "99495")


def test_usd_account_with_decimal_comma_text_and_rate_formula(world):
    """Tab USD thật: E là chữ "568,38", F = E × I (tỷ giá cột I)."""
    formula = {"value": 15346260, "formula": "=E4*I4"}
    line = row(4, 11, A1, formula, usd="568,38", label="USD")
    line[8] = 27000
    other = [*line]; other[4] = "0,1"; other[5] = {"value": 2700, "formula": "=E4*I4"}
    setup(world, [line], [other])
    item = only(preview(world))
    assert (item["status"], item["customer_usd"], item["internal_usd"], item["diff_vnd"], item["currency"]) == ("CONFLICT", "568.38", "0.10", "15343560", "USD")


def test_rounding_is_half_up_and_blank_usd_equals_zero(world):
    setup(world, [row(4, 11, A1, Decimal("100.5"))], [row(4, 11, A1, 101, usd="0")])
    assert only(preview(world))["status"] == "MATCHED"


@pytest.mark.parametrize(("vnd", "usd", "cell"), [
    (broken(), None, "F4"), ("abc", None, "F4"), ("7.215", None, "F4"), (None, None, "F4"), (500, broken(text="#REF!"), "E4"),
    ({"value": 0, "formula": "=E4*I4"}, None, "F4"),
])
def test_broken_or_ambiguous_customer_cell_is_skipped_with_address(world, vnd, usd, cell):
    setup(world, [row(4, 11, A1, vnd, usd=usd), row(5, None, A2, 700)], [], public_merges=[merge(4, 5)])
    result = preview(world)
    assert result["summary"]["skipped_error"] == 1 and result["summary"]["add"] == 1  # dòng hỏng không chặn dòng tốt
    bad = result["items"][0]
    assert bad["status"] == "SKIPPED_ERROR" and bad["default_selected"] is False
    assert bad["cells"] == [f"Sheet khách {cell}"] and cell in bad["message"]


def test_broken_date_never_borrows_previous_day(world):
    setup(world, [row(4, 11, A1, 500), SEPARATOR, row(6, broken(), A2, 600), row(7, None, A3, 700)], [], public_merges=[merge(6, 7)])
    result = preview(world)
    assert result["summary"]["add"] == 1
    assert [(i["date"], i["ad_account_id"], i["cells"]) for i in result["items"] if i["status"] == "SKIPPED_ERROR"] == [
        (None, A2, ["Sheet khách A6"]), (None, A3, ["Sheet khách A7"])]


def test_broken_internal_row_blocks_a_false_add(world):
    """Dòng nội bộ hỏng ID cùng ngày có thể chính là dòng đang tìm → không được kết luận là dòng mới."""
    setup(world, [row(4, 11, A1, 500)], [row(4, 11, f"{A1},{A2}", 500)])
    result = preview(world)
    assert result["summary"]["add"] == 0 and result["summary"]["skipped_error"] == 2
    assert any("dòng hỏng" in item["message"] for item in result["items"])


def test_duplicate_key_is_not_summed_or_picked(world):
    setup(world, [row(4, 11, A1, 500), row(5, 11, A1, 600)], [row(4, 11, A1, 500)])
    item = only(preview(world))
    assert item["status"] == "SKIPPED_ERROR" and "4, 5" in item["message"]


def test_fee_total_and_receipt_columns_never_leave_the_service(world):
    left = row(4, 11, A1, 500, right=(424242, 434343, 444444, "x", A2, 454545))
    right = row(4, 11, A1, 500, right=(1, 2, 3))
    right[6], right[7] = broken(), 999  # G:H hỏng/khác không ảnh hưởng kết quả
    setup(world, [left], [right])
    result = preview(world)
    assert only(result)["status"] == "MATCHED"
    text = json.dumps(result)
    for secret in ("111222", "333444", "424242", "434343", "444444", "454545", "555666777", "987654321", "=F"):
        assert secret not in text


@pytest.mark.parametrize(("header", "scope", "text"), [
    (("", None, "Ngày", "Chênh"), None, "Khách có theo dõi Chênh O:P — tự kiểm tra trước khi chọn"),
    (("Chênh lệch",), None, "Khách có theo dõi Chênh cột M"),
    ((), "A:L", "chỉ được đọc A:L"),
])
def test_customer_tracking_difference_is_warned_and_never_preselected(world, header, scope, text):
    setup(world, [row(4, 11, A1, 500), row(5, 11, A2, 600), row(6, 11, A3, 700)], [])
    book = world.books[INTERNAL] = Book({"KHO 7": tab([row(4, 11, A1, 400), row(5, 11, A2, 600)], extra_header=header)})
    read = book.read_sheet_detail
    book.read_sheet_detail = lambda title: {**read(title), **({"read_scope": scope} if scope else {})}
    items = {item["status"]: item for item in preview(world)["items"]}
    assert set(items) == {"ADD", "CONFLICT", "MATCHED"}  # vẫn xem được chênh lệch, không cấm chọn
    for status in ("ADD", "CONFLICT"):
        assert items[status]["default_selected"] is False and text in items[status]["warning"]
    assert items["MATCHED"]["warning"] is None


def test_inactive_paused_and_filtered_customers_are_not_read(world):
    customer = setup(world, [row(4, 11, A1, 500)], [])
    assert preview(world, customer_ids=[customer.id])["summary"]["customers_checked"] == 1
    assert preview(world, customer_ids=[customer.id + 999])["items"] == []
    for field, value in (("daily_report_paused", True), ("is_active", False)):
        customer.is_active, customer.daily_report_paused = True, False
        setattr(customer, field, value)
        world.db.commit()
        result = preview(world)
        assert result["summary"]["customers_checked"] == 0 and result["items"] == []


@pytest.mark.parametrize(("case", "text"), [
    ("no_link", "public_sheet_url"), ("no_month", "không có tab tháng 12/2026"), ("read", "quota"), ("hidden", "đang bị ẩn"),
    ("gone", "không còn tab"), ("structure", "sai cấu trúc"), ("crash", "Không đọc được dữ liệu"),
])
def test_customer_level_errors_are_isolated(world, case, text):
    customer = setup(world, [row(4, 11, A1, 500)], [row(4, 11, A1, 500)], hidden=("KHO 7",) if case == "hidden" else ())
    key = next(k for k in world.books if k != INTERNAL)
    if case == "no_link":
        customer.public_sheet_url = None
    elif case == "no_month":
        world.books[key] = Book({"NIKA T11": tab([])})
    elif case == "read":
        world.books[key].fail = SheetsAPIError("vượt quota", status_code=429)
    elif case == "gone":
        world.db.query(SheetReportCustomerLink).update({"sheet_id": 77})
    elif case == "structure":
        world.books[key] = Book({"NIKA T12": [[None] * 6, [None] * 6, ["NGÀY", "x", "ID TK", "x", "VND", "USD"], row(4, 11, A1, 500)[:6]]})
    elif case == "crash":
        world.books[key].fail = RuntimeError("secret-internal-detail")
    world.db.commit()
    item = only(preview(world))
    assert item["status"] == "SKIPPED_ERROR" and text in item["message"] and "secret" not in item["message"]


def test_internal_only_rows_are_counted_not_listed(world):
    setup(world, [], [row(4, 11, A1, 500)])
    result = preview(world)
    assert result["items"] == [] and result["summary"]["internal_only"] == 1


def test_defaults_to_yesterday_vietnam_and_rejects_other_periods(world):
    setup(world, [row(4, 11, A1, 500), row(5, 12, A1, 600)], [])
    now = datetime.fromisoformat("2026-12-11T18:30:00+00:00")  # đã sang 12/12 ở Việt Nam
    result = service.preview_customer_sheet_sync(world.db, world.source, now=now)
    assert (result["date_from"], result["date_to"], result["summary"]["add"]) == ("2026-12-11", "2026-12-11", 1)
    assert preview(world, date_to="2026-12-12")["summary"]["add"] == 2
    url = f"/api/v1/sheet-report-sources/{world.source.id}/sync-from-customer-sheets/preview"
    for body in ({"date_from": "2026-12-12", "date_to": "2026-12-11"}, {"date_from": "2026-11-30", "date_to": "2026-12-01"}):
        assert world.client.post(url, json=body, headers=headers(world.owner)).status_code == 400
    assert world.client.post(url.replace(f"/{world.source.id}/", "/999/"), json={}, headers=headers(world.owner)).status_code == 404


def test_internal_workbook_failure_is_502(world):
    setup(world, [row(4, 11, A1, 500)], [], fail=SheetsAPIError("hết quota", status_code=429))
    response = world.client.post(f"/api/v1/sheet-report-sources/{world.source.id}/sync-from-customer-sheets/preview",
                                 json={"date_from": "2026-12-11"}, headers=headers(world.owner))
    assert response.status_code == 502 and "hết quota" in response.json()["detail"]


def test_staff_forbidden_and_no_sheet_is_read(world):
    setup(world, [row(4, 11, A1, 500)], [])
    response = world.client.post(f"/api/v1/sheet-report-sources/{world.source.id}/sync-from-customer-sheets/preview", json={}, headers=headers(world.staff))
    assert response.status_code == 403
    assert all(not any(book.calls.values()) for book in world.books.values())


def _google_payload(title, sheet_id, rows):
    def cell(raw):
        raw = raw if isinstance(raw, dict) else {"value": raw}
        value, out = raw.get("value"), {}
        if value is not None:
            out["effectiveValue"] = {"stringValue" if isinstance(value, str) else "numberValue": value}
        if raw.get("formula"):
            out["userEnteredValue"] = {"formulaValue": raw["formula"]}
        if raw.get("formatted"):
            out["formattedValue"] = raw["formatted"]
        if raw.get("nf"):
            out["effectiveFormat"] = {"numberFormat": raw["nf"]}
        return out
    return {"properties": {"locale": "vi_VN"}, "sheets": [{
        "properties": {"sheetId": sheet_id, "title": title, "gridProperties": {"rowCount": 50, "columnCount": 15}},
        "data": [{"rowData": [{"values": [cell(c) for c in r]} for r in rows]}]}]}


def test_real_connector_sends_only_get_and_database_is_untouched(world, monkeypatch):
    """Chạy connector thật với HTTP giả: chỉ GET, 0 lệnh ghi; không đổi DB."""
    monkeypatch.setattr(REAL_CONNECTOR, "_bearer_token", lambda self: "fixture-token")
    monkeypatch.setattr(sheets, "GoogleSheetsConnector", REAL_CONNECTOR)
    setup(world, [], [])
    public = _google_payload("NIKA T12", 5, tab([row(4, 11, A1, broken()), row(5, 11, A2, 700)]))
    internal = _google_payload("KHO 7", 0, tab([], extra_header=()))
    methods = []

    def send(self, request, **_):
        methods.append((request.method, request.url.host))
        payload = internal if INTERNAL in str(request.url) else public
        return httpx.Response(200, json=payload, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    statements = []
    event.listen(world.db.get_bind(), "before_cursor_execute", lambda conn, cur, sql, *_: statements.append(sql.split()[0].upper()))
    result = service.preview_customer_sheet_sync(world.db, world.source, date_from=date(2026, 12, 11))
    assert (result["summary"]["add"], result["summary"]["skipped_error"]) == (1, 1), result
    assert "#VALUE!" in result["items"][0]["message"]
    assert methods and {method for method, _ in methods} == {"GET"} and {host for _, host in methods} == {"sheets.googleapis.com"}
    assert set(statements) == {"SELECT"} and not world.db.dirty and not world.db.new
