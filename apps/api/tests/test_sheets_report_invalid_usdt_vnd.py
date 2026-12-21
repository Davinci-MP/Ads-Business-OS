"""HTTP 500 khi sync nguồn Sheets: ô quy đổi VND (cột K) của khoản nhận USDT không phải số (#VALUE!, chữ)."""
from decimal import Decimal

import pytest

from app.connectors.sheets import MockSheetsConnector
from app.services.sheets_report import _build_customer_report, _safe_amount

VND = {"type": "CURRENCY", "pattern": '#,##0 [$đ-42A]'}


def _tab(k_values):
    rows = [
        ["JOKER", "", "", "", "", "", "", "", "T11/2026", 100, "", ""],
        [""] * 12,
        ["Ngày", "Tên TK", "ID TK", "Tiêu", "USD", "VND", "Phí 4%", "Tổng", "", "USDT", "", "Tỷ giá"],
        ["18/12", "VND", "3491929321209045", "", "", {"value": 1000000, "nf": VND}, 40000, 1040000, "", "", "", ""],
    ]
    for i, k in enumerate(k_values):
        row = [""] * 12
        row[9] = 10          # J: USDT nhận
        row[10] = k          # K: quy đổi VND
        row[11] = 26000
        rows.append(row)
    return rows


def _report(k_values):
    conn = MockSheetsConnector(workbook={"JOKER T12": _tab(k_values)})
    return _build_customer_report(
        {"title": "JOKER T12", "sheet_id": 1}, conn.read_sheet_detail("JOKER T12"),
        linked_summary_rows=[], source_period="2026-12",
    )


@pytest.mark.parametrize("bad", [None, "", "#VALUE!", "abc", "1.234.567", " "])
def test_invalid_usdt_vnd_does_not_crash_and_valid_rows_still_summed(bad):
    tab = _report([260000, bad, 520000])  # không được ném InvalidOperation
    deposits = [d for d in tab.get("deposits", []) if d["kind"] == "RECEIPT"]
    assert len(deposits) == 3
    totals = next(iter(tab["period_totals"].values()))
    assert Decimal(totals["usdt_received"]) == Decimal(30)
    assert Decimal(totals["usdt_received_vnd"]) == Decimal(780000)
    warnings = [i for i in tab["issues"] if "quy đổi VND" in i["message"]]
    if bad in (None, "", " "):
        assert not warnings  # ô trống: không phải lỗi, chỉ bỏ qua
    else:
        assert len(warnings) == 1 and warnings[0]["severity"] == "warning"
        assert totals.get("usdt_received_vnd_needs_review") is True


def test_all_invalid_gives_no_vnd_total_not_zero():
    tab = _report(["#VALUE!", "abc"])
    totals = next(iter(tab["period_totals"].values()))
    assert totals["usdt_received_vnd"] is None  # không ghi đè bằng 0
    assert len([i for i in tab["issues"] if "quy đổi VND" in i["message"]]) == 2


def test_safe_amount():
    assert _safe_amount("260000") == Decimal(260000)
    assert _safe_amount("260000 đ") == Decimal(260000)
    assert _safe_amount(Decimal("1.5")) == Decimal("1.5")
    for v in (None, "", "#VALUE!", "abc", "NaN", "Infinity", True, "1.234.567"):
        assert _safe_amount(v) is None
