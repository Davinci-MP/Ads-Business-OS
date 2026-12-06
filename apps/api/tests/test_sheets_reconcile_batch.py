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


def test_month_batch_reads_metadata_once_per_workbook_and_each_tab_once(ctx, monkeypatch):
    w = ctx
    a = customer(w, "ALPHA", gid=1)
    b = customer(w, "BETA", gid=2)
    alias = customer(w, "ALIAS", gid=1)
    other = customer(w, "GAMMA", book="OTHER_FILE_1234567890", gid=1)
    calls = Counter()
    offset = [0]

    def get(url, *, params, **kwargs):
        book = url.rsplit("/", 1)[-1]
        title = params.get("ranges")
        calls[book, title] += 1
        if not title:
            titles = ["ALPHA T12", "BETA T12"] if book.startswith("TEAM") else ["GAMMA T12"]
            return httpx.Response(200, json={"sheets": [{"properties": {"sheetId": i + 1, "title": t}} for i, t in enumerate(titles)]})
        value = (202 if "BETA" in title else 101 if "ALPHA" in title else 303) + offset[0]
        return httpx.Response(200, json={"sheets": [{"properties": {"title": title}, "data": [{"rowData": [
            {"values": [{"effectiveValue": {"numberValue": value}}]}]}]}]})

    monkeypatch.setattr(sheets.httpx, "get", get)
    # Parsing is covered by Sheets report tests; retain the real connector/HTTP path here.
    monkeypatch.setattr("app.services.sheets_report._build_customer_report", lambda meta, detail, **kw: {
        "sheet_id": meta["sheet_id"], "tab_source_totals": {"spend_vnd": {"value": str(detail["rows"][0][0])}},
    })
    assert post(w)["total_customers"] == 4
    assert calls["TEAM_FILE_1234567890", None] == calls["OTHER_FILE_1234567890", None] == 1
    details = {key: value for key, value in calls.items() if key[1]}
    assert len(details) == 3 and set(details.values()) == {1}
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert [rows[c.id]["sheet_spend_vnd"] for c in (a, b, alias, other)] == ["101", "202", "101", "303"]

    offset[0] = 1000
    post(w)  # New run must fetch again rather than reuse stale values/errors.
    assert set(calls.values()) == {2}
    rows = {r["id"]: r for r in w.client.get(f"{BASE}?month=2026-12", headers=headers(w.owner)).json()}
    assert rows[a.id]["sheet_spend_vnd"] == "1101"


@pytest.mark.parametrize("status,reason,attempts", [
    (403, "thiếu quyền Service Account", 1),
    (404, "không tìm thấy file/tab Google Sheet", 1),
    (429, "vượt giới hạn lượt đọc/quota", 3),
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


def test_429_retries_short_backoff_then_caches_only_success(monkeypatch):
    statuses = iter([429, 429, 200])
    calls, sleeps = [], []
    monkeypatch.setattr(sheets.random, "uniform", lambda *a: 0)
    monkeypatch.setattr(sheets.time, "sleep", sleeps.append)

    def get(*a, **kw):
        calls.append(1)
        return httpx.Response(next(statuses), json={"sheets": []})

    monkeypatch.setattr(sheets.httpx, "get", get)
    with sheets.sheets_read_batch():
        assert connector().list_sheets() == []
        assert connector().list_sheets() == []
    assert len(calls) == 3 and sleeps == [0.5, 1.0]


@pytest.mark.parametrize("header,expected_calls,expected_sleeps", [("1.5", 3, [1.5, 1.5]), ("60", 1, []), ("bad", 3, [0.5, 1.0])])
def test_retry_after_is_honored_without_long_blocking(monkeypatch, header, expected_calls, expected_sleeps):
    calls, sleeps = [], []
    monkeypatch.setattr(sheets.random, "uniform", lambda *a: 0)
    monkeypatch.setattr(sheets.time, "sleep", sleeps.append)
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: calls.append(1) or httpx.Response(429, headers={"Retry-After": header}, json={}))
    with pytest.raises(sheets.SheetsAPIError, match="429.*quota"):
        connector().list_sheets()
    assert len(calls) == expected_calls and sleeps == expected_sleeps


def test_deadline_keeps_the_original_429_and_does_not_sleep_past_budget(monkeypatch):
    clock, sleeps, calls = [0.0], [], []

    def sleep(seconds):
        sleeps.append(seconds); clock[0] += seconds

    monkeypatch.setattr(sheets, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(sheets.random, "uniform", lambda *a: 0)
    monkeypatch.setattr(sheets.httpx, "get", lambda *a, **kw: calls.append(1) or httpx.Response(429, json={}))
    with pytest.raises(sheets.SheetsAPIError, match="429.*quota"):
        connector(deadline=1.0).list_sheets()
    assert len(calls) == 2 and sleeps == [0.5]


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
