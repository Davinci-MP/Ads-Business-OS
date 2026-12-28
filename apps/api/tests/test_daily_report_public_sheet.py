"""D-124: báo cáo ngân sách gửi khách CHỈ đọc Sheet khách xem (`public_sheet_url`), đúng tab tháng, parse ngày Việt Nam.

Tái hiện sự cố 19/12/2026 11:21: 21 khách bị báo "CHƯA CẬP NHẬT" dù nhân viên đã nhập số liệu ngày 18/12.
"""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.connectors.sheets import MockSheetsConnector, SheetsAPIError
from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.services import customer_sheets
from app.services.app_settings import save_telegram_daily_report_config
from app.services.customer_sheets import NoMonthTabError, _resolve_strict_month_meta, parse_flexible_sheet_date
from app.services.daily_customer_report import (
    DAILY_REPORT_AUDIT_ACTION, DAILY_REPORT_WAITING_ACTION, build_customer_daily_report,
    run_daily_customer_report_job, run_daily_report_retry_job,
)
from app.services.sheets_report import _build_customer_report

VN = ZoneInfo("Asia/Ho_Chi_Minh")
ADMIN = "1000"
VND = {"type": "CURRENCY", "pattern": '#,##0 [$đ-42A]'}
NUM = {"type": "NUMBER", "pattern": "#,##0"}


def at(day, h=11, m=20, month=12, year=2026):
    return datetime(year, month, day, h, m, tzinfo=VN)


def tab_rows(dates, spend=250000, balance=5000000):
    """Tab khách theo mapping chuẩn: A=Ngày, C=ID TK, F=VND, G=Phí, H=Tổng, J=USDT, L1=Số dư."""
    rows = [["", "", "", "", "", "", "", "", "", "", "Số dư", {"value": balance, "nf": NUM}],
            [""] * 12,
            ["Ngày", "", "ID TK", "", "", "VND", "Phí", "Tổng", "", "USDT", "", ""]]
    for d in dates:
        rows.append([d, "VND", "3491929321209045", "", "", {"value": spend, "nf": VND}, {"value": 10000, "nf": NUM},
                     {"value": spend + 10000, "nf": NUM}, "", "", "", ""])
    return rows


class FakeSheets(MockSheetsConnector):
    """Connector giả theo spreadsheet_id; ghi lại tab đã đọc và có thể ném lỗi (vd. 429)."""
    registry: dict[str, "FakeSheets"] = {}
    requested: list[tuple[str, str]] = []

    def __init__(self, workbook, *, fail=None):
        super().__init__(workbook=workbook)
        self.fail = fail
        self.sid = ""

    def list_sheets(self):
        metas = super().list_sheets()
        return [{**m, "hidden": False} for m in metas]

    def read_sheet_detail(self, sheet_title):
        FakeSheets.requested.append((self.sid, sheet_title))
        if self.fail is not None:
            raise self.fail
        return super().read_sheet_detail(sheet_title)


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())


@pytest.fixture
def world(isolated_db, monkeypatch):
    db = isolated_db
    db.query(Customer).update({"is_active": False})
    save_telegram_daily_report_config(db, enabled=True, send_time="11:20", min_updated_ratio_pct=0)
    db.commit()
    FakeSheets.registry = {}
    FakeSheets.requested = []

    def factory(spreadsheet_id=None, use_mock=False, **kw):
        conn = FakeSheets.registry[spreadsheet_id]
        conn.sid = spreadsheet_id
        return conn

    monkeypatch.setattr("app.connectors.sheets.GoogleSheetsConnector", factory)
    tg = TelegramBotConnector(bot_token="x", admin_chat_id=ADMIN, allowed_chat_ids=[ADMIN], use_mock=True)
    return db, tg


def add(db, name, chat, workbook, *, fail=None, sheet_url=None):
    sid = f"PUBLICSHEET{chat}abcdefghijklmnopqrstuvwxyz"
    FakeSheets.registry[sid] = FakeSheets(workbook, fail=fail)
    c = Customer(name=name, telegram_chat_id=chat, telegram_username=f"u{chat}", is_active=True,
                 public_sheet_url=f"https://docs.google.com/spreadsheets/d/{sid}/edit#gid=0", sheet_url=sheet_url)
    db.add(c)
    db.commit()
    return c


def customer_msgs(tg):
    return [m for m in tg.sent_messages if m["chat_id"] != ADMIN]


def admin_msgs(tg):
    return [m for m in tg.sent_messages if m["chat_id"] == ADMIN and not m["text"].startswith("Báo cáo chi tiêu ngày")]  # D-126: tổng kết có test riêng


# --- 6a. Parse ngày Việt Nam ---

@pytest.mark.parametrize("raw", ["18/12", "18/12/2026", "18-12-2026", "18.12.2026", "18/12/2026 0:00:00", "18/12/26", 46374, "46374", "2026-12-18"])
def test_parse_vietnamese_date_formats(raw):
    assert parse_flexible_sheet_date(raw, default_year=2026) == "2026-12-18"


def test_parse_is_day_first_and_never_guesses_us_format():
    assert parse_flexible_sheet_date("05/12/2026") == "2026-12-05"      # DD/MM, không phải MM/DD
    assert parse_flexible_sheet_date("12/18/2026") is None               # tháng 18 không tồn tại → không đoán


def test_year_less_date_uses_year_of_the_tab_not_current_year():
    """Qua 1/1: dòng 31/12 của tab T12 phải là năm của tab, kể cả khi đồng hồ đã sang năm mới."""
    assert parse_flexible_sheet_date("31/12", default_year=2026) == "2026-12-31"
    conn = FakeSheets({"JOKER T12": tab_rows(["30/12", "31/12"])})
    meta = conn.list_sheets()[0]
    # kỳ 2025-12 ≠ năm hiện tại của máy: trước khi sửa, "31/12" bị hiểu theo năm hiện tại
    tab = _build_customer_report(meta, conn.read_sheet_detail("JOKER T12"), linked_summary_rows=[], source_period="2025-12")
    assert [d["business_date"] for d in tab["daily"]] == ["2025-12-30", "2025-12-31"]


# --- 6b. Ca 19/12/2026: dòng 18/12 ở nhiều định dạng, đọc từ public_sheet_url ---

@pytest.mark.parametrize("dates", [
    ["17/12", "18/12"], ["17/12/2026", "18/12/2026"], ["17-12-2026", "18-12-2026"], ["18.12.2026"],
    ["18/12/2026 0:00:00"], [46373, 46374],
])
def test_19_12_2026_yesterday_row_found_in_public_sheet(world, dates):
    db, tg = world
    c = add(db, "JOKER", "8001", {"JOKER T12": tab_rows(dates)})
    data = build_customer_daily_report(db, c, now=at(19))
    assert data["sheet_status"] == "OK" and data["sheet_fresh"] is True
    assert data["yesterday_totals"] == {"VND": "250000"} and data["yesterday_date"] == "18/12/2026"
    res = run_daily_customer_report_job(db, notifier=tg, now=at(19))
    assert (res["sent"], res["waiting"], res["admin_notified"]) == (1, 0, False)
    assert [m["chat_id"] for m in customer_msgs(tg)] == ["8001"] and admin_msgs(tg) == []


def test_row_for_17_12_only_means_no_spend_yesterday_not_waiting(world):
    """D-128: nhân viên không tạo dòng cho ngày khách không tiêu → tab hợp lệ thiếu dòng 18/12 = chi tiêu 0, không treo chờ."""
    db, tg = world
    c = add(db, "STALE", "8002", {"STALE T12": tab_rows(["16/12", "17/12"])})
    data = build_customer_daily_report(db, c, now=at(19))
    assert data["sheet_status"] == "OK" and data["sheet_fresh"] is True and data["yesterday_row_missing"] is True
    assert data["yesterday_totals"] == {}
    res = run_daily_customer_report_job(db, notifier=tg, now=at(19))
    assert (res["sent"], res["waiting"], res["admin_notified"], res["skipped_filtered"]) == (0, 0, False, 1)
    assert admin_msgs(tg) == [] and customer_msgs(tg) == []


def test_untrusted_tab_structure_without_yesterday_row_still_waits(world):
    """Tab không nhận diện được cột ID TK (lỗi cấu trúc/parse) thì KHÔNG đoán là không tiêu: vẫn NO_YESTERDAY_ROW chờ gửi bù."""
    db, tg = world
    rows = tab_rows(["16/12", "17/12"])
    rows[2][2] = "Mã khác"  # header C3 không phải "ID TK"
    c = add(db, "BADHDR", "8012", {"BADHDR T12": rows})
    assert build_customer_daily_report(db, c, now=at(19))["sheet_status"] == "NO_YESTERDAY_ROW"
    res = run_daily_customer_report_job(db, notifier=tg, now=at(19))
    assert (res["sent"], res["waiting"], res["admin_notified"]) == (0, 1, True)
    assert "LỖI CẤU TRÚC SHEET" in admin_msgs(tg)[0]["text"] and "BADHDR" in admin_msgs(tg)[0]["text"]


def test_stale_internal_snapshot_and_sheet_url_do_not_affect_customer_report(world):
    """Snapshot đối soát nội bộ cũ + sheet_url trỏ Sheet khác (không có dòng 18/12) → vẫn gửi theo Sheet khách xem."""
    db, tg = world
    FakeSheets.registry["INTERNALSHEETabcdefghijklmnopqrstuvwxyz"] = FakeSheets({"JOKER T12": tab_rows(["16/12", "17/12"])})
    c = add(db, "JOKER", "8003", {"JOKER T12": tab_rows(["17/12", "18/12"])},
            sheet_url="https://docs.google.com/spreadsheets/d/INTERNALSHEETabcdefghijklmnopqrstuvwxyz/edit#gid=0")
    src = SheetReportSource(period="2026-12", spreadsheet_id="INTERNALSHEETabcdefghijklmnopqrstuvwxyz", name="T12",
                            mapping_version="v1", mapping_config={}, active=True, sync_enabled=False)
    db.add(src); db.flush()
    db.add(SheetReportCustomerLink(source_id=src.id, sheet_id=1, source_title="JOKER", customer_id=c.id, active=True))
    db.add(SheetReportSnapshot(source_id=src.id, read_at=at(19, 11, 0), mapping_version="v1", mapping_config={}, quality="READY",
                               report={"status": "READY", "customers": [{"sheet_id": 1, "source_sheet": "JOKER",
                                       "tab_source_totals": {}, "daily": [{"business_date": "2026-12-17", "spend_by_currency": {"VND": "1"}}]}]}))
    db.commit()
    res = run_daily_customer_report_job(db, notifier=tg, now=at(19))
    assert (res["sent"], res["waiting"]) == (1, 0)
    assert {sid for sid, _ in FakeSheets.requested} == {c.public_sheet_url.split("/d/")[1].split("/")[0]}  # chỉ đọc Sheet khách xem
    assert "250,000" in customer_msgs(tg)[0]["text"]


# --- 6c. Lỗi 429 tách khỏi "chưa cập nhật" ---

def test_429_is_read_error_reported_separately_and_retried(world):
    db, tg = world
    ok = add(db, "OKAY", "8004", {"OKAY T12": tab_rows(["18/12"])})
    quota = SheetsAPIError("vượt giới hạn lượt đọc/quota Google Sheets API; hãy thử lại sau.", status_code=429)
    a = add(db, "BUSY_A", "8005", {"BUSY_A T12": tab_rows(["18/12"])}, fail=quota)
    b = add(db, "BUSY_B", "8006", {"BUSY_B T12": tab_rows(["18/12"])}, fail=quota)
    res = run_daily_customer_report_job(db, notifier=tg, now=at(19))
    assert (res["sent"], res["waiting"]) == (1, 2)
    assert res["admin_notified"] is False and res["read_error_notified"] is True and res["no_month_tab_notified"] is False
    (notice,) = admin_msgs(tg)
    assert "LỖI ĐỌC SHEET" in notice["text"] and "CHƯA CẬP NHẬT" not in notice["text"]
    assert "BUSY_A" in notice["text"] and "BUSY_B" in notice["text"] and "429" in notice["text"] and "OKAY" not in notice["text"]
    # lượt phút sau: không gửi lại cảnh báo, không đọc lại khách đang chờ
    again = run_daily_customer_report_job(db, notifier=tg, now=at(19, 11, 21))
    assert again["read_error_notified"] is False and len(admin_msgs(tg)) == 1
    # Sheet hết quá tải → lượt gửi bù 11:50 gửi cho 2 khách đang READ_ERROR, đúng 1 tin/khách
    FakeSheets.registry[a.public_sheet_url.split("/d/")[1].split("/")[0]].fail = None
    FakeSheets.registry[b.public_sheet_url.split("/d/")[1].split("/")[0]].fail = None
    retry = run_daily_report_retry_job(db, notifier=tg, now=at(19, 11, 50))
    assert (retry["sent"], retry["still_waiting"]) == (2, 0)
    assert sorted(m["chat_id"] for m in customer_msgs(tg)) == ["8004", "8005", "8006"]
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == DAILY_REPORT_AUDIT_ACTION)).all()) == 3
    assert len(admin_msgs(tg)) == 1


def test_read_error_detail_is_recorded_without_leaking_to_customer(world):
    db, tg = world
    c = add(db, "ERR", "8007", {"ERR T12": tab_rows(["18/12"])}, fail=SheetsAPIError("boom", status_code=500))
    data = build_customer_daily_report(db, c, now=at(19))
    assert data["sheet_status"] == "READ_ERROR" and "500" in data["sheet_error"]
    run_daily_customer_report_job(db, notifier=tg, now=at(19))
    row = db.scalar(select(AuditLog).where(AuditLog.action == DAILY_REPORT_WAITING_ACTION))
    assert row.detail["sheet_status"] == "READ_ERROR" and "500" in row.detail["sheet_error"]
    assert customer_msgs(tg) == []


# --- 6d. Tab tháng: không đọc nhầm T11, nhận T12 / T12/2026 / Tháng 12 không kèm tên khách ---

def _metas(*titles, gid_title=None):
    return [{"sheet_id": i, "title": t, "hidden": False} for i, t in enumerate(titles)]


@pytest.mark.parametrize("titles,expected", [
    (["JOKER T11", "JOKER T12"], "JOKER T12"),
    (["JOKER T11", "JOKER T12/2026"], "JOKER T12/2026"),
    (["T11", "T12/2026"], "T12/2026"),          # ca gốc: trước đây rơi về T11 theo gid
    (["T11/2026", "T12/2026"], "T12/2026"),
    (["T11", "T12"], "T12"),
    (["Tháng 11", "Tháng 12"], "Tháng 12"),
    (["Tháng 11/2026", "Tháng 12/2026"], "Tháng 12/2026"),
    (["JOKER T11", "T12 JOKER"], "T12 JOKER"),
])
def test_strict_month_tab_resolution(titles, expected):
    c = Customer(name="JOKER")
    # gid=0 luôn trỏ tab đầu tiên (tháng cũ): không được dùng làm đường lui
    meta = _resolve_strict_month_meta(c, 0, "2026-12", _metas(*titles))
    assert meta is not None and meta["title"] == expected


@pytest.mark.parametrize("titles", [["T11"], ["JOKER T11"], ["JOKER"], ["T12/2025"], ["Tháng 12/2025", "T11"], []])
def test_no_month_tab_never_falls_back_to_gid_or_other_month(titles):
    assert _resolve_strict_month_meta(Customer(name="JOKER"), 0, "2026-12", _metas(*titles)) is None


def test_hidden_month_tab_is_ignored():
    metas = [{"sheet_id": 1, "title": "T12", "hidden": True}, {"sheet_id": 0, "title": "T11", "hidden": False}]
    assert _resolve_strict_month_meta(Customer(name="X"), 0, "2026-12", metas) is None


def test_t12_2026_is_read_and_t11_is_never_read(world):
    db, tg = world
    c = add(db, "JOKER", "8008", {"T11": tab_rows(["17/11", "18/11"], spend=111), "T12/2026": tab_rows(["17/12", "18/12"], spend=250000)})
    data = build_customer_daily_report(db, c, now=at(19))
    assert data["sheet_status"] == "OK" and data["yesterday_totals"] == {"VND": "250000"}
    assert [t for _, t in FakeSheets.requested] == ["T12/2026"]


def test_missing_month_tab_is_reported_separately_and_stays_in_retry_list(world):
    db, tg = world
    c = add(db, "NOTAB", "8009", {"NOTAB T11": tab_rows(["18/12"])})  # chỉ có tab tháng cũ (dù có cả dòng 18/12)
    with pytest.raises(NoMonthTabError):
        customer_sheets.read_customer_public_month_tab(c, period="2026-12")
    res = run_daily_customer_report_job(db, notifier=tg, now=at(19))
    assert (res["sent"], res["waiting"], res["admin_notified"], res["no_month_tab_notified"]) == (0, 1, False, True)
    (notice,) = admin_msgs(tg)
    assert "THIẾU TAB THÁNG" in notice["text"] and "NOTAB" in notice["text"] and "CHƯA CẬP NHẬT" not in notice["text"]
    assert FakeSheets.requested == []  # không đọc nhầm tab T11
    # Admin tạo tab T12 → lượt bù gửi đúng 1 lần; không gửi lại cảnh báo
    FakeSheets.registry[c.public_sheet_url.split("/d/")[1].split("/")[0]]._workbook["NOTAB T12"] = tab_rows(["18/12"])
    retry = run_daily_report_retry_job(db, notifier=tg, now=at(19, 11, 50))
    assert (retry["sent"], retry["still_waiting"]) == (1, 0) and len(admin_msgs(tg)) == 1


# --- 6e. Chuyển năm: 1/1/2027, dòng 31/12 ---

def test_new_year_boundary_reads_december_tab_and_finds_31_12(world):
    db, tg = world
    c = add(db, "JOKER", "8010", {"JOKER T12": tab_rows(["30/12", "31/12"]), "JOKER T1": tab_rows([], spend=0)})
    data = build_customer_daily_report(db, c, now=at(1, month=1, year=2027))
    assert data["yesterday_date"] == "31/12/2026" and data["sheet_status"] == "OK"
    assert data["yesterday_totals"] == {"VND": "250000"} and data["period"] == "2027-01"
    res = run_daily_customer_report_job(db, notifier=tg, now=at(1, month=1, year=2027))
    assert (res["sent"], res["waiting"]) == (1, 0)


# --- Quyết định D-124: khách chưa có public_sheet_url bị bỏ qua (NO_SHEET), không lấy số từ nguồn khác ---

def test_customer_without_public_sheet_is_skipped_as_no_sheet(world):
    db, tg = world
    internal = "INTERNALONLYabcdefghijklmnopqrstuvwxyz0"
    FakeSheets.registry[internal] = FakeSheets({"X T12": tab_rows(["18/12"])})
    db.add(Customer(name="X", telegram_chat_id="8011", telegram_username="ux", is_active=True,
                    sheet_url=f"https://docs.google.com/spreadsheets/d/{internal}/edit", internal_sheet_url="https://x/y"))
    db.commit()
    res = run_daily_customer_report_job(db, notifier=tg, now=at(19))
    assert (res["eligible"], res["sent"], res["no_sheet"]) == (0, 0, 1) and tg.sent_messages == [] and FakeSheets.requested == []
