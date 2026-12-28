"""D-133 giai đoạn 2: ghi Sheet khách → Sheet nội bộ, chỉ trên workbook giả trong bộ nhớ."""
import copy
import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, select

from app.core.config import settings
from app.models.finance import AuditLog
from app.models.sheet_reports import SheetReportCustomerLink
from app.services import customer_sheet_sync_writer as writer
from app.services.sheet_report_store import source_lock
from tests.fake_internal_sheet import FakeWorkbook
from tests.test_customer_sheet_sync_preview import A1, A2, A3, DATE, INTERNAL, Book, merge, row, tab, world  # noqa: F401
from tests.test_staff_dashboard_rbac import headers, workspace  # noqa: F401

TAB = "KHO 7"
GREEN = {"backgroundColor": {"red": 0, "green": 1, "blue": 0}}
D = lambda day: (date(2026, 12, day) - date(1899, 12, 30)).days  # noqa: E731


def cell(value, **fmt):
    return {"value": value, "fmt": fmt}


def usd_row(n, day, act, usd, rate, *, vnd=None, **extra):
    line = row(n, day, act, {"value": vnd, "formula": f"=E{n}*I{n}"} if vnd is None or isinstance(vnd, (int, Decimal)) else vnd, usd=usd, label="USD", **extra)
    line[5]["value"] = (Decimal(str(usd).replace(",", ".")) * rate if usd and rate else 0) if vnd is None else vnd
    line[8] = rate
    return line


def separator(n):
    """Dòng xanh merge A:H nhưng J:L vẫn có tiền nhận, như Sheet thật."""
    return [cell(None, **GREEN)] + [None] * 8 + [400, {"value": 1, "formula": f"=J{n}*L{n}"}, 26300]


def receipts(line, n):
    return [*line[:9], 300, {"value": 1, "formula": f"=J{n}*L{n}"}, 26210]


@pytest.fixture
def sync(world, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "internal_sheet_sync_writes_enabled", True)
    monkeypatch.setattr(writer, "InternalSheetClient", lambda spreadsheet_id: world.books[spreadsheet_id])
    engine = create_engine(f"sqlite:///{tmp_path}/lock.db")
    world.lock = lambda source_id: source_lock(SimpleNamespace(get_bind=lambda: engine), source_id)
    monkeypatch.setattr(writer, "source_lock", lambda session, source_id: world.lock(source_id))

    def setup(customer_rows, internal_rows, *, public_merges=(), merges=(), header=(), customer=0, hidden=()):
        c = world.customers[customer]
        c.name, key = f"KHÁCH {customer}", f"PUBLIC{c.id}abcdefghijklmnopqrstuvwxyz"
        c.public_sheet_url = f"https://docs.google.com/spreadsheets/d/{key}/edit"
        world.books[key] = Book({"T12": tab(customer_rows)}, {"T12": list(public_merges)})
        world.books[INTERNAL] = FakeWorkbook({TAB: tab(internal_rows, extra_header=header)}, {TAB: list(merges)}, hidden=hidden)
        world.db.add(SheetReportCustomerLink(source_id=world.source.id, sheet_id=0, source_title=TAB, customer_id=c.id))
        world.db.commit()
        return world.books[INTERNAL]

    def call(kind, body, user=None):
        return world.client.post(f"/api/v1/sheet-report-sources/{world.source.id}/sync-from-customer-sheets/{kind}", json=body, headers=headers(user or world.owner))

    def preview(first=11, last=None):
        response = call("preview", {"date_from": f"2026-12-{first:02}", "date_to": f"2026-12-{last or first:02}"})
        assert response.status_code == 200, response.text
        return response.json()

    def body(result, items=None):
        keys = ("customer_id", "date", "ad_account_id", *writer._SEEN)
        chosen = items if items is not None else [i for i in result["items"] if i["status"] in ("ADD", "CONFLICT")]
        return {"date_from": result["date_from"], "date_to": result["date_to"], "confirm": True, "items": [{k: i[k] for k in keys} for i in chosen]}

    def run(first=11, last=None):
        response = call("execute", body(preview(first, last)))
        assert response.status_code == 200, response.text
        return response.json()

    world.setup, world.call, world.preview, world.body, world.run = setup, call, preview, body, run
    return world


def base():
    """Hai khối ngày 9 và 10/12, mỗi khối có dòng phân cách; J:L đầy tiền nhận."""
    return [receipts(row(4, 9, A1, 100), 4), separator(5), receipts(row(6, 10, A1, 200), 6), separator(7)], [merge(5, 5, 8), merge(7, 7, 8)]


def side(book):
    return {k: v["entered"] for k, v in book.grid[TAB].items() if k[1] >= 9}


def test_add_new_day_vnd_and_usd_with_merge_separator_and_fee_formula(sync):
    rows, merges = base()
    rows[2] = receipts(usd_row(6, 10, A2, Decimal("3.06"), 27000), 6)
    for r in (0, 2):  # phí hai dòng khác nhau: phải lấy dòng gần nhất, không hardcode
        rows[r][6]["formula"] = f"=F{4 + r}*{4 if r else 5}%"
    rows[0][5] = {"value": 100, "nf": {"type": "CURRENCY", "pattern": "#,##0 đ"}}
    customer = [row(4, 11, A1, 45200000), usd_row(5, None, A2, "27,11", 27000), row(6, None, A3, 61668)]
    book = sync.setup(customer, rows, merges=merges, public_merges=[merge(4, 6)])
    before = side(book)
    assert [i["default_selected"] for i in sync.preview()["items"]] == [True] * 3
    result = sync.run()
    assert result["summary"] == {"added": 3, "updated": 0, "skipped": 0, "failed": 0, "unknown": 0}
    assert book.line(TAB, 8) == [D(11), "VND", A1, None, None, 45200000, "=F8*4%", "=F8+G8", None]
    assert book.line(TAB, 9) == [None, "USD", A2, None, Decimal("27.11"), "=E9*I9", "=F9*4%", "=F9+G9", 27000]
    assert book.line(TAB, 10) == [None, "VND", A3, None, None, 61668, "=F10*4%", "=F10+G10", None]
    assert book.value(TAB, 9, 5) == Decimal("731970")
    assert (7, 10, 0, 1) in book.merged[TAB] and (10, 11, 0, 8) in book.merged[TAB]
    grid = book.grid[TAB]
    assert grid[(11, 0)]["fmt"]["backgroundColor"]["green"] == 1 and grid[(11, 0)]["entered"] is None
    assert grid[(8, 0)]["fmt"]["numberFormat"] == DATE and grid[(8, 5)]["fmt"]["numberFormat"]["type"] == "CURRENCY"
    assert {grid[(r, c)]["fmt"]["border"] for r in range(8, 12) for c in range(8)} == {"SOLID"}
    assert side(book) == before and book.line(TAB, 6)[:3] == [D(10), "USD", A2]
    assert {i["status"] for i in sync.preview()["items"]} == {"MATCHED"}  # quét lại: không ghi trùng lần hai


def test_add_usd_without_any_usd_template_writes_rate_formula(sync):
    rows, merges = base()
    book = sync.setup([usd_row(4, 11, A2, Decimal("24.73"), 27000)], rows, merges=merges)
    assert sync.run()["summary"]["added"] == 1
    assert book.line(TAB, 8) == [D(11), "USD", A2, None, Decimal("24.73"), "=E8*I8", "=F8*5%", "=F8+G8", 27000]


def test_add_to_existing_days_and_between_days_keeps_rows_below(sync):
    rows = [receipts(row(4, 9, A1, 100), 4), receipts(row(5, None, A2, 150), 5), separator(6), receipts(row(7, 11, A1, 300), 7), separator(8)]
    book = sync.setup([row(4, 9, A1, 100), row(5, None, A2, 150), row(6, None, A3, 160), row(7, 10, A1, 200), row(8, 11, A1, 300), row(9, None, A2, 310)],
                      rows, merges=[merge(4, 5), merge(6, 6, 8), merge(8, 8, 8)], public_merges=[merge(4, 6), merge(8, 9)])
    before = side(book)
    assert sync.run(9, 11)["summary"]["added"] == 3
    got = [book.line(TAB, r, "ACF") for r in range(4, 13)]
    assert got == [[D(9), A1, 100], [None, A2, 150], [None, A3, 160], [None] * 3, [D(10), A1, 200], [None] * 3, [D(11), A1, 300], [None, A2, 310], [None] * 3]
    assert sorted(book.merged[TAB]) == [(3, 6, 0, 1), (6, 7, 0, 8), (8, 9, 0, 8), (9, 11, 0, 1), (11, 12, 0, 8)]
    for r in (4, 5, 6, 8, 10, 11):
        assert book.line(TAB, r, "GH") == [f"=F{r}*5%", f"=F{r}+G{r}"]
    assert side(book) == before
    assert {i["status"] for i in sync.preview(9, 11)["items"]} == {"MATCHED"}


def test_two_new_days_after_a_block_without_separator_and_full_grid(sync):
    book = sync.setup([row(4, 10, A1, 1), row(5, 11, A1, 2), row(6, 12, A1, 3)], [row(4, 10, A1, 1)])
    book.rows[TAB] = 4
    sync.run(11, 12)
    assert [book.line(TAB, r, "AF") for r in range(4, 10)] == [[D(10), 1], [None, None], [D(11), 2], [None, None], [D(12), 3], [None, None]]
    assert book.merged[TAB] and all(book.grid[TAB][(r, 0)]["fmt"]["backgroundColor"]["green"] == 1 for r in (5, 7, 9))


def test_conflict_updates_only_the_input_cells(sync):
    internal = [receipts(row(4, 11, A1, 90000), 4), receipts(usd_row(5, None, A2, Decimal("24.73"), 27000), 5)]
    customer = [row(4, 11, A1, 99064), usd_row(5, None, A2, Decimal("27.11"), 27000)]
    book = sync.setup(customer, internal, merges=[merge(4, 5)], public_merges=[merge(4, 5)])
    before = {k: v["entered"] for k, v in book.grid[TAB].items()}
    assert all(not i["default_selected"] and not i["blocked"] for i in sync.preview()["items"])
    assert sync.run()["summary"] == {"added": 0, "updated": 2, "skipped": 0, "failed": 0, "unknown": 0}
    after = {k: v["entered"] for k, v in book.grid[TAB].items()}
    assert {k: after[k] for k in after if after[k] != before.get(k)} == {(4, 5): 99064, (5, 4): Decimal("27.11")}
    assert book.value(TAB, 5, 5) == Decimal("731970")


def test_blank_internal_rate_is_filled_and_formula_kept(sync):
    internal = usd_row(4, 11, A2, Decimal("27.11"), None)
    book = sync.setup([usd_row(4, 11, A2, Decimal("27.11"), 27000)], [internal])
    assert sync.run()["summary"]["updated"] == 1
    assert book.line(TAB, 4, "EFI") == [Decimal("27.11"), "=E4*I4", 27000]


@pytest.mark.parametrize("usd", [Decimal("24.73"), Decimal("27.11")])
def test_different_internal_rate_is_warned_and_never_overwritten(sync, usd):
    book = sync.setup([usd_row(4, 11, A2, Decimal("27.11"), 27000)], [usd_row(4, 11, A2, usd, 26500, vnd=Decimal("731970") if usd == Decimal("27.11") else None)])
    item, = sync.preview()["items"]
    assert (item["status"], item["default_selected"], item["customer_rate"], item["internal_rate"]) == ("CONFLICT", False, "27000", "26500")
    assert "I4" in item["blocked"] and "không tự ghi đè" in item["blocked"]
    result = sync.run()
    assert result["summary"]["skipped"] == 1 and not book.batches


@pytest.mark.parametrize("rate", [None, 0, -1, "abc", {"value": None, "formula": "=X1", "formatted": "#REF!"}])
def test_customer_usd_without_valid_rate_is_an_error_not_zero(sync, rate):
    line = usd_row(4, 11, A2, Decimal("27.11"), 27000)
    line[8] = rate
    sync.setup([line], base()[0], merges=base()[1])
    item, = sync.preview()["items"]
    assert item["status"] == "SKIPPED_ERROR" and "I4" in item["message"] and "Sheet khách I4" in item["cells"]


def test_difference_customer_is_not_preselected_but_can_be_written(sync):
    rows, merges = base()
    rows[0] += [None, None, "9/12", 777]
    book = sync.setup([row(4, 11, A1, 500)], rows, merges=merges, header=("", None, "Ngày", "Chênh"))
    before = side(book)
    item, = sync.preview()["items"]
    assert item["warning"] and not item["default_selected"] and not item["blocked"]
    assert sync.run()["summary"]["added"] == 1 and side(book) == before


def test_duplicate_internal_rows_block_the_whole_tab(sync):
    """Như JOKER 23/12: hai dòng nội bộ trùng ngày + ID TK dù tiền khớp."""
    internal = [row(4, 10, A1, 1), row(5, 11, A1, 500), row(6, 11, A1, 500)]
    book = sync.setup([row(4, 11, A1, 500), row(5, 11, A2, 600)], internal)
    items = {i["ad_account_id"]: i for i in sync.preview()["items"]}
    assert items[A1]["status"] == "SKIPPED_ERROR"
    assert items[A2]["status"] == "ADD" and not items[A2]["default_selected"] and "trùng dòng ngày 11/12" in items[A2]["blocked"] and "5, 6" in items[A2]["blocked"]
    assert sync.run()["summary"]["skipped"] == 1 and not book.batches


@pytest.mark.parametrize(("customer", "internal", "text"), [
    ([row(4, 8, A1, 5)], [row(4, 9, A1, 1)], "chưa có dòng mẫu trước ngày"),
    ([row(4, 8, A1, 5)], [row(4, 9, A1, 1), row(5, 7, A1, 1)], "không theo thứ tự"),
    ([row(4, 8, A3, 5), row(5, 8, A1, 1), row(6, 8, A2, 1)], [row(4, 8, A1, 1), row(5, 9, A1, 1), row(6, 8, A2, 1)], "nhiều chỗ"),
    ([row(4, 8, A2, 5)], [[*row(4, 7, A1, 1)[:6], 5, 6]], "Không có dòng mẫu"),
    ([row(4, 8, A1, 5)], [row(4, 8, A1, {"value": 1, "formula": "=1+0"})], "là công thức khác"),
    ([usd_row(4, 8, A1, 2, 27000)], [row(4, 8, A1, 1)], "khác loại tiền"),
    ([usd_row(4, 8, A1, 2, 27000, vnd=54001)], [row(4, 7, A1, 1)], "không bằng E×I"),
])
def test_uncertain_layout_is_blocked_with_reason(sync, customer, internal, text):
    book = sync.setup(customer, internal)
    item, = [i for i in sync.preview(8)["items"] if i["status"] != "MATCHED"]
    assert item["status"] in ("ADD", "CONFLICT") and text in item["blocked"] and not item["default_selected"]
    assert sync.run(8)["summary"]["skipped"] == 1 and not book.batches


def test_bounded_total_formula_blocks_append(sync):
    rows, merges = base()
    book = sync.setup([row(4, 11, A1, 5)], rows, merges=merges)
    book.grid[TAB][(1, 5)]["entered"] = "=SUM(F4:F7)"
    assert "chỉ cộng tới dòng 7" in sync.preview()["items"][0]["blocked"]


def test_changed_sheet_between_scan_and_write_is_not_written(sync):
    rows, merges = base()
    book = sync.setup([row(4, 11, A1, 5)], rows, merges=merges)
    payload = sync.body(sync.preview())
    public = sync.books[next(k for k in sync.books if k != INTERNAL)]
    public._workbook["T12"][3][5] = 6  # nhân viên sửa Sheet khách sau khi Admin quét
    assert sync.call("execute", payload).json()["results"][0]["message"].startswith("Số liệu trên Sheet đã đổi")
    book.before_write = lambda: book.grid[TAB].__setitem__((4, 5), {"entered": 999, "fmt": {}})  # sửa Sheet nội bộ sát lúc ghi
    result = sync.run()
    assert result["summary"]["skipped"] == 1 and "vừa có người sửa" in result["results"][0]["message"] and not book.batches


def test_hidden_tab_is_skipped(sync):
    rows, merges = base()
    book = sync.setup([row(4, 11, A1, 5)], rows, merges=merges)
    payload = sync.body(sync.preview())
    book.hidden = {TAB}
    result = sync.call("execute", payload).json()
    assert result["summary"]["skipped"] == 1 and "đang bị ẩn" in result["results"][0]["message"] and not book.batches


def test_off_by_default_forbidden_for_staff_and_requires_confirm(sync, monkeypatch):
    from app.core.config import Settings
    assert Settings.model_fields["internal_sheet_sync_writes_enabled"].default is False
    rows, merges = base()
    book = sync.setup([row(4, 11, A1, 5)], rows, merges=merges)
    result = sync.preview()
    assert result["writes_enabled"] is True
    payload = sync.body(result)
    assert sync.call("execute", payload, sync.staff).status_code == 403
    assert sync.call("execute", {**payload, "confirm": False}).status_code == 422
    assert sync.call("execute", {**payload, "items": payload["items"] * 2}).status_code == 400
    monkeypatch.setattr(settings, "customer_sheets_writes_enabled", True)  # cờ ghi bill không mở luồng này
    for env, flag in (("production", False), ("staging", True), ("local", True)):
        monkeypatch.setattr(settings, "app_env", env)
        monkeypatch.setattr(settings, "internal_sheet_sync_writes_enabled", flag)
        response = sync.call("execute", payload)
        assert response.status_code == 403 and "đang tắt" in response.json()["detail"]
        assert sync.preview()["writes_enabled"] is False
    assert not book.batches and not sync.db.scalars(select(AuditLog).where(AuditLog.action.like("CUSTOMER_SHEET_SYNC%"))).all()


def test_same_source_lock_blocks_second_write(sync):
    rows, merges = base()
    book = sync.setup([row(4, 11, A1, 5)], rows, merges=merges)
    payload = sync.body(sync.preview())
    with sync.lock(sync.source.id):
        assert sync.call("execute", payload).status_code == 409
    assert not book.batches
    assert sync.call("execute", payload).json()["summary"]["added"] == 1
    assert sync.call("execute", payload).json()["summary"]["skipped"] == 1 and len(book.batches) == 1  # bấm lại: không ghi trùng


def test_audit_log_records_actor_and_rows(sync):
    rows, merges = base()
    sync.setup([row(4, 10, A1, 250), row(5, 11, A1, 5)], rows, merges=merges)
    sync.run(10, 11)
    started, done = sync.db.scalars(select(AuditLog).where(AuditLog.action.like("CUSTOMER_SHEET_SYNC%")).order_by(AuditLog.id)).all()
    assert (started.action, done.action, done.actor, done.entity_id) == ("CUSTOMER_SHEET_SYNC_STARTED", "CUSTOMER_SHEET_SYNC_FINISHED", "owner", str(sync.source.id))
    assert done.detail["source_id"] == sync.source.id and done.detail["completed"] is True
    assert done.detail["summary"] == {"added": 1, "updated": 1, "skipped": 0, "failed": 0, "unknown": 0}
    assert {(r["date"], r["ad_account_id"], r["result"]) for r in done.detail["rows"]} == {("2026-12-10", A1, "UPDATED"), ("2026-12-11", A1, "ADDED")}
    assert not any(word in json.dumps(done.detail).lower() for word in ("token", "bearer", "private_key"))


@pytest.mark.parametrize(("status", "result", "text"), [(403, "FAILED", "Người chỉnh sửa"), (429, "FAILED", "429"), (503, "UNKNOWN", "Chưa chắc"), (None, "UNKNOWN", "Chưa chắc")])
def test_google_failure_is_reported_and_write_is_never_retried(sync, monkeypatch, status, result, text):
    rows, merges = base()
    book = sync.setup([row(4, 11, A1, 5)], rows, merges=merges)
    monkeypatch.undo()
    monkeypatch.setattr("app.services.spend_reconciliation._get_google_write_token", lambda: "fixture-token")
    client, posts = writer.InternalSheetClient(INTERNAL), []

    def send(self, request, **_):
        posts.append((request.method, str(request.url), json.loads(request.content)))
        if status is None:
            raise httpx.ReadTimeout("x")
        return httpx.Response(status, json={}, request=request)

    monkeypatch.setattr(httpx.Client, "send", send)
    with pytest.raises(writer.InternalSheetError) as error:
        client.batch_update([{"x": {"numberValue": Decimal("27.11")}}])
    assert text in str(error.value) and error.value.uncertain is (result == "UNKNOWN") and "fixture-token" not in str(error.value)
    assert posts == [("POST", f"https://sheets.googleapis.com/v4/spreadsheets/{INTERNAL}:batchUpdate", {"requests": [{"x": {"numberValue": 27.11}}]})]
    assert not book.batches


def test_failed_tab_is_isolated_and_audited(sync, monkeypatch):
    rows, merges = base()
    book = sync.setup([row(4, 11, A1, 5)], rows, merges=merges)
    payload = sync.body(sync.preview())
    monkeypatch.setattr(book, "batch_update", lambda _: (_ for _ in ()).throw(writer.InternalSheetError("hết giờ", uncertain=True)))
    assert sync.call("execute", payload).json()["summary"]["unknown"] == 1
    done = sync.db.scalars(select(AuditLog).where(AuditLog.action == "CUSTOMER_SHEET_SYNC_FINISHED")).one()
    assert done.detail["rows"][0]["result"] == "UNKNOWN"


def test_read_tab_only_requests_a_to_i(monkeypatch):
    urls = []
    monkeypatch.setattr("app.services.spend_reconciliation._get_google_write_token", lambda: "fixture-token")
    monkeypatch.setattr(httpx.Client, "send", lambda self, request, **_: urls.append(request.url) or httpx.Response(200, json={"sheets": [{}]}, request=request))
    writer.InternalSheetClient(INTERNAL).read_tab("LOCK", 90)
    assert urls[0].params["ranges"] == "'LOCK'!A1:I90"


def test_wrong_internal_account_id_is_reported_and_never_added_as_a_second_row(sync):
    """Như NIKA 24/12: nội bộ nhập sai ID TK. Chỉ báo, không thêm hàng; sửa đúng ID thì thành dòng lệch tiền."""
    internal = [receipts(row(4, 10, A2, 13374057), 4), separator(5)]
    book = sync.setup([row(4, 10, A1, 15686600), row(5, 11, A1, 300)], internal)
    before = copy.deepcopy(book.grid)
    scan = sync.preview(10, 11)
    items = {i["date"]: i for i in scan["items"]}
    wrong = items["2026-12-10"]
    assert wrong["status"] == "ADD" and not wrong["default_selected"]
    assert all(text in wrong["blocked"] for text in ("10/12", A2, "13.374.057 đ", "dòng 4", "sai ID TK"))
    assert items["2026-12-11"]["blocked"] is None and items["2026-12-11"]["default_selected"]  # ngày khác không bị vạ lây
    result = sync.call("execute", sync.body(scan, [wrong])).json()  # kể cả khi client cố gửi dòng bị chặn
    assert result["summary"]["skipped"] == 1 and "sai ID TK" in result["results"][0]["message"]
    assert not book.batches and book.grid == before

    book.grid[TAB][(4, 2)]["entered"] = A1  # Admin sửa đúng ID trên Sheet nội bộ
    fixed, = sync.preview(10)["items"]
    assert fixed["status"] == "CONFLICT" and fixed["blocked"] is None and not fixed["default_selected"]
