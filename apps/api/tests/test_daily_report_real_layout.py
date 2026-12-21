"""Ma trận thật từ production (NIKA T12, JOKER T12): I1="T11/2026" cũ, cột A gộp ô theo ngày, dòng kẻ xanh trống."""
from decimal import Decimal

from app.connectors.sheets import MockSheetsConnector
from app.services.daily_customer_report import _yesterday_totals
from app.services.sheets_report import _build_customer_report

VND = {"type": "CURRENCY", "pattern": '#,##0 [$đ-42A]'}
GREEN = (0.0, 1.0, 0.0)


def _money(v):
    return {"value": v, "nf": VND}


def _row(day, acct, vnd):
    fee = int(vnd * Decimal("0.05"))
    return [day, "VND", acct, "", "", _money(vnd), _money(fee), _money(vnd + fee), "", "", "", ""]


def _sep():
    return [{"value": "", "bg": GREEN}] + [{"value": "", "bg": GREEN} for _ in range(7)] + [""] * 9


def _head(name, fee_label):
    return [
        [name, "", "", "", "", _money(91148341), _money(4557417), _money(95705758), "T11/2026",
         _money(5170809), _money(78560000), _money(-11974949), "", "", "", "", ""],
        ["", "", "", "", "", "", "", "", "", "", "NS NHẬN", "CÒN", "", "", "", "", ""],
        ["NGÀY", "TÊN TK", "ID TK", "Tiêu", "USD", "VND", fee_label, "Tổng", "", "USDT", "", "Tỉ giá", "TT", "ID TK", "Phí Cấp TKQC", "", ""],
    ]


def _report(title, rows, merges):
    conn = MockSheetsConnector(workbook={title: rows}, merges={title: merges})
    meta = {"title": title, "sheet_id": 1}
    return _build_customer_report(meta, conn.read_sheet_detail(title), linked_summary_rows=[], source_period="2026-12")


def _nika():
    rows = _head("NIKA", "Phí 4%")
    # 0-based index = row_number-1; dòng 4,5 trống để bảng bắt đầu từ row 6 như ảnh
    rows += [[""] * 17, [""] * 17]
    def day(d, items):
        start = len(rows) + 1
        for i, (a, v) in enumerate(items):
            rows.append(_row(d if i == 0 else "", a, Decimal(v)))
        rows.append(_sep())
        return start, len(items)
    spans = [day("18/12", [("1486676398495855", 5000000)]),
             day("19/12", [("1486676398495855", 15195668), ("4323953151199610", 11342631)]),
             day("20/12", [("1486676398495855", 13089820), ("4323953151199610", 9294420), ("1088824120199868", 15348)])]
    merges = [{"start_row": s - 1, "end_row": s - 1 + n, "start_col": 0, "end_col": 1} for s, n in spans]
    return rows, merges


def _joker():
    rows = _head("JOKER", "Phí 5%") + [[""] * 17, [""] * 17]
    def day(d, items):
        start = len(rows) + 1
        for i, (a, v) in enumerate(items):
            rows.append(_row(d if i == 0 else "", a, Decimal(v)))
        rows.append(_sep())
        return start, len(items)
    spans = [day("18/12", [("394527241695900", 16407988)]),
             day("19/12", [("394527241695900", 6195473), ("441872704277861", 8802597), ("357424205782101", 7392601)]),
             day("20/12", [("394527241695900", 2172187), ("357424205782101", 1978042)])]
    merges = [{"start_row": s - 1, "end_row": s - 1 + n, "start_col": 0, "end_col": 1} for s, n in spans]
    return rows, merges


def test_nika_t12_yesterday_totals_with_stale_i1_and_merged_dates():
    rows, merges = _nika()
    tab = _report("NIKA T12", rows, merges)
    assert _yesterday_totals(tab, "2026-12-19") == {"VND": Decimal("26538299")}
    assert _yesterday_totals(tab, "2026-12-20") == {"VND": Decimal("22399588")}


def test_joker_t12_yesterday_totals_with_stale_i1_and_merged_dates():
    rows, merges = _joker()
    tab = _report("JOKER T12", rows, merges)
    assert _yesterday_totals(tab, "2026-12-19") == {"VND": Decimal("22390671")}
    assert _yesterday_totals(tab, "2026-12-20") == {"VND": Decimal("4150229")}


def test_toro_variant_blank_l3_and_header_not_read_from_i1():
    rows, merges = _nika()
    rows[2][11] = ""  # TORO: L3 trống
    rows[0][8] = "T11/2026"  # I1 cũ không được dùng suy ra tháng/ngày
    tab = _report("TORO T12", rows, merges)
    assert tab["field_status"]["ad_account_id"]["status"] != "UNIDENTIFIED"
    assert _yesterday_totals(tab, "2026-12-19") == {"VND": Decimal("26538299")}
    assert tab["observed_date_from"] == "2026-12-18" and tab["observed_date_to"] == "2026-12-20"
    assert _yesterday_totals(tab, "2026-11-19") is None


def test_ambiguous_header_inside_main_block_is_still_not_guessed():
    rows, merges = _nika()
    rows[2][4] = "ID TK"  # E3 cũng là "ID TK" → trùng ngay trong khối chính A:H
    tab = _report("NIKA T12", rows, merges)
    assert tab["field_status"]["ad_account_id"]["status"] == "UNIDENTIFIED"
    assert _yesterday_totals(tab, "2026-12-19") is None


def test_blank_green_separator_rows_are_not_accounts():
    rows, merges = _nika()
    tab = _report("NIKA T12", rows, merges)
    assert len(tab["account_rows"]) == 6
    assert all(r["business_date"] for r in tab["account_rows"])
