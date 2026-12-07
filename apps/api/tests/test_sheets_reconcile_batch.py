from collections import Counter
from types import SimpleNamespace

import httpx
import pytest

from app.connectors import sheets
from app.models import Customer
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

BASE = "/api/v1/customers"


@pytest.fixture
def ctx(workspace, monkeypatch):  # noqa: F811
    w = workspace
    for c in w.customers:
        c.is_active = False
    w.db.commit()
    monkeypatch.setattr(sheets.GoogleSheetsConnector, "_bearer_token", lambda self: "fixture-google-bearer")
    monkeypatch.setattr(sheets.random, "uniform", lambda *args: 0)
    monkeypatch.setattr(sheets.time, "sleep", lambda seconds: None)
    return w


def customer(w, name, book="TEAM_FILE_1234567890", gid=1):
    c = Customer(name=name, public_sheet_url=f"https://docs.google.com/spreadsheets/d/{book}/edit#gid={gid}")
    w.db.add(c); w.db.commit()
    return c


def post(w):
    response = w.client.post(f"{BASE}/reconcile-month", headers=headers(w.owner), json={"month": "2026-12"})
    assert response.status_code == 200, response.text
    return response.json()


def test_month_batch_reads_metadata_once_per_workbook_and_all_tabs_in_one_grid_request(ctx, monkeypatch):
    w = ctx
    a = customer(w, "ALPHA", gid=1)
    b = customer(w, "BETA", gid=2)
    alias = customer(w, "ALIAS", gid=1)
    other = customer(w, "GAMMA", book="OTHER_FILE_1234567890", gid=1)
    calls = []  # (workbook, kind, ranges) — mọi request thật tới Google
    offset = [0]

    def get(url, *, params, **kwargs):
        book = url.rsplit("/", 1)[-1]
        items = list(params.items()) if isinstance(params, dict) else list(params)
        ranges = tuple(value for key, value in items if key == "ranges")
        if not ranges:
            calls.append((book, "metadata", ()))
            titles = ["ALPHA T12", "BETA T12"] if book.startswith("TEAM") else ["GAMMA T12"]
            return httpx.Response(200, json={"sheets": [{"properties": {"sheetId": i + 1, "title": t}} for i, t in enumerate(titles)]})
        calls.append((book, "grid", ranges))

        def sheet(title):
            value = (202 if "BETA" in title else 101 if "ALPHA" in title else 303) + offset[0]
            return {"properties": {"title": title}, "data": [{"rowData": [
                {"values": [{"effectiveValue": {"numberValue": value}}]}]}]}

        return httpx.Response(200, json={"sheets": [sheet(title) for title in ranges]})

    monkeypatch.setattr(sheets.httpx, "get", get)
    # Parsing is covered by Sheets report tests; retain the real connector/HTTP path here.
    monkeypatch.setattr("app.services.sheets_report._build_customer_report", lambda meta, detail, **kw: {
        "sheet_id": meta["sheet_id"], "tab_source_totals": {"spend_vnd": {"value": str(detail["rows"][0][0])}},
    })
    assert post(w)["total_customers"] == 4
    # 2 workbook × (1 metadata + 1 request gộp mọi tab của workbook đó) = 4 request, không request đọc lẻ từng tab.
    assert Counter((book, kind) for book, kind, _ in calls) == Counter({
        ("TEAM_FILE_1234567890", "metadata"): 1, ("TEAM_FILE_1234567890", "grid"): 1,
        ("OTHER_FILE_1234567890", "metadata"): 1, ("OTHER_FILE_1234567890", "grid"): 1,
    })
    grid = {book: set(ranges) for book, kind, ranges in calls if kind == "grid"}
    assert grid == {"TEAM_FILE_1234567890": {"ALPHA T12", "BETA T12"}, "OTHER_FILE_1234567890": {"GAMMA T12"}}
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert [rows[c.id]["sheet_spend_vnd"] for c in (a, b, alias, other)] == ["101", "202", "101", "303"]

    offset[0] = 1000
    calls.clear()
    post(w)  # New run must fetch again rather than reuse stale values/errors.
    assert len(calls) == 4
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert rows[a.id]["sheet_spend_vnd"] == "1101"


@pytest.mark.parametrize("status,reason,attempts", [
    (403, "thiếu quyền Service Account", 1),
    (404, "không tìm thấy file/tab Google Sheet", 1),
    (429, "vượt giới hạn lượt đọc/quota", 6),  # 1 lần gọi + 5 lần thử lại, rồi dùng chung lỗi cho cả workbook
])
def test_original_status_and_reason_reach_problems_and_saved_customer_error(ctx, monkeypatch, status, reason, attempts):
    w = ctx
    customers = [customer(w, "Error A"), customer(w, "Error B", gid=2)]
    calls = []

    def get(*args, **kwargs):
        calls.append(1)
        # Raw server messages may contain sensitive data; only known status/reasons are exposed.
        return httpx.Response(status, json={"error": {"message": "private-token-must-not-escape", "code": status}})

    monkeypatch.setattr(sheets.httpx, "get", get)
    body = post(w)
    assert body["no_data_count"] == 2
    assert len(calls) == attempts  # failures are shared too; no retry storm for the same workbook
    for problem in body["problems"]:
        assert str(status) in problem["reason"] and reason in problem["reason"]
        assert "private-token" not in problem["reason"]
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    for c in customers:
        assert str(status) in rows[c.id]["sheet_error"] and reason in rows[c.id]["sheet_error"]
        assert rows[c.id]["sheet_spend_vnd"] is None


def connector(**kwargs):
    return sheets.GoogleSheetsConnector(spreadsheet_id="fixture-workbook", access_token="fixture-google-bearer", use_mock=False, **kwargs)


def fake_clock(monkeypatch):
    """Đồng hồ giả: sleep chỉ tăng đồng hồ, nên kiểm tra chính xác tổng thời gian chờ mà không ngủ thật."""
    clock, sleeps = [0.0], []

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(sheets, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(sheets.random, "uniform", lambda *a: 0)
    return clock, sleeps


def test_429_retries_with_exponential_backoff_then_caches_only_success(monkeypatch):
    statuses = iter([429, 429, 200])
    calls = []
    _, sleeps = fake_clock(monkeypatch)

    def get(*a, **kw):
        calls.append(1)
        return httpx.Response(next(statuses), json={"sheets": []})

    monkeypatch.setattr(sheets.httpx, "get", get)
    with sheets.sheets_read_batch():
        assert connector().list_sheets() == []
        assert connector().list_sheets() == []
    assert len(calls) == 3 and sleeps == [2.0, 4.0]  # thành công mới được cache; lượt đọc thứ hai không gọi lại


def test_429_gives_up_after_the_attempt_limit_with_the_original_error(monkeypatch):
    calls = []
    _, sleeps = fake_clock(monkeypatch)
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: calls.append(1) or httpx.Response(429, json={}))
    with pytest.raises(sheets.SheetsAPIError, match="429.*quota"):
        connector().list_sheets()
    assert len(calls) == 6 and sleeps == [2.0, 4.0, 8.0, 16.0, 20.0]  # 50s, vẫn trong ngân sách 75s


@pytest.mark.parametrize("header,expected_sleeps", [("10", [10.0]), ("1.5", [2.0]), ("bad", [2.0])])
def test_retry_after_is_honored_but_never_below_the_backoff(monkeypatch, header, expected_sleeps):
    statuses, calls = iter([429, 200]), []
    _, sleeps = fake_clock(monkeypatch)

    def get(*a, **kw):
        calls.append(1)
        status = next(statuses)
        return httpx.Response(status, headers={"Retry-After": header} if status == 429 else {}, json={"sheets": []})

    monkeypatch.setattr(sheets.httpx, "get", get)
    assert connector().list_sheets() == []
    assert len(calls) == 2 and sleeps == expected_sleeps


def test_long_retry_after_waits_once_then_stops_when_the_retry_budget_is_spent(monkeypatch):
    calls = []
    _, sleeps = fake_clock(monkeypatch)
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: calls.append(1) or httpx.Response(429, headers={"Retry-After": "60"}, json={}))
    with pytest.raises(sheets.SheetsAPIError, match="429.*quota"):
        connector().list_sheets()
    # Ngân sách mặc định 75s: chờ trọn 60s theo Retry-After một lần, lần sau không đủ thời gian nên trả 429 gốc.
    assert len(calls) == 2 and sleeps == [60.0]


def test_deadline_keeps_the_original_429_and_does_not_sleep_past_budget(monkeypatch):
    calls = []
    _, sleeps = fake_clock(monkeypatch)
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: calls.append(1) or httpx.Response(429, json={}))
    with pytest.raises(sheets.SheetsAPIError, match="429.*quota"):
        connector(deadline=3.0).list_sheets()
    assert len(calls) == 2 and sleeps == [2.0]  # lần chờ 4s kế tiếp vượt deadline nên không ngủ


@pytest.mark.parametrize("quota", [{"errors": [{"reason": "userRateLimitExceeded"}]}, {"status": "RESOURCE_EXHAUSTED"}])
def test_403_quota_and_disabled_api_are_not_mislabeled_as_missing_file_permission(monkeypatch, quota):
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: httpx.Response(403, json={
        "error": quota}))
    with pytest.raises(sheets.SheetsAPIError, match="403.*quota") as exc:
        connector().list_sheets()
    assert not isinstance(exc.value, sheets.SheetsAuthError)
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: httpx.Response(403, json={
        "error": {"details": [{"reason": "SERVICE_DISABLED"}]}}))
    with pytest.raises(sheets.SheetsAPIError, match="403.*chưa được bật"):
        connector().list_sheets()


def test_batch_cache_isolates_credentials_copies_and_cleans_up_after_exception(monkeypatch):
    calls = []
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: calls.append(1) or httpx.Response(200, json={"nested": [1]}))
    with pytest.raises(RuntimeError):
        with sheets.sheets_read_batch():
            first = connector()._api_get("/fixture", {})
            first["nested"].append(2)
            assert connector()._api_get("/fixture", {}) == {"nested": [1]}
            different = sheets.GoogleSheetsConnector(spreadsheet_id="fixture-workbook", access_token="other-fixture-bearer", use_mock=False)
            different._api_get("/fixture", {})
            raise RuntimeError("fixture batch interrupted")
    assert sheets._READ_BATCH_CACHE.get() is None
    connector()._api_get("/fixture", {})
    assert len(calls) == 3


@pytest.mark.parametrize("status", [403, 404, 429])
def test_team_sync_keeps_the_google_status_and_specific_reason(ctx, monkeypatch, status):
    w = ctx
    team = w.teams[0]
    team.spreadsheet_id = "TEAM_FILE_1234567890"
    w.db.commit()
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: httpx.Response(status, json={}))
    response = w.client.post(f"/api/v1/teams/{team.id}/sync-sheet-links?month=12", headers=headers(w.owner))
    assert response.status_code == status
    assert str(status) in response.json()["detail"]
    assert {403: "Service Account", 404: "không tìm thấy", 429: "quota"}[status] in response.json()["detail"]


def test_concurrent_batches_do_not_share_cache_or_results(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    calls = []
    barrier = Barrier(2)

    def get(*a, **kw):
        calls.append(1)
        barrier.wait(timeout=5)
        return httpx.Response(200, json={"sheets": []})

    def batch(_):
        with sheets.sheets_read_batch():
            assert connector().list_sheets() == connector().list_sheets() == []
        assert sheets._READ_BATCH_CACHE.get() is None

    monkeypatch.setattr(sheets.httpx, "get", get)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(batch, range(2)))
    assert len(calls) == 2
