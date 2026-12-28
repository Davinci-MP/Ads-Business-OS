"""Kiểm thử báo cáo ngân sách hàng ngày qua Telegram cho khách hàng (Sheet snapshot + TelegramOutbox idempotency)."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import func, select

from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.models.customer import Customer
from app.models.finance import TelegramOutbox
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSnapshot, SheetReportSource
from app.services.app_settings import save_telegram_daily_report_config
from app.services.daily_customer_report import (
    build_customer_daily_report,
    format_customer_daily_report_html,
    run_daily_customer_report_job,
)


@pytest.fixture(autouse=True)
def _master_key(monkeypatch):
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())


def test_daily_customer_report_bo_qua_khach_thieu_info_format_5_dong_va_chong_gui_trung(db, monkeypatch):
    # Cô lập dữ liệu Customer khỏi các test trước đó trong cùng SQLite session
    db.query(Customer).update({"is_active": False})
    db.flush()

    now_vn = datetime(2026, 11, 30, 10, 0, tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    now_utc = now_vn.astimezone(timezone.utc)

    # Khách đủ điều kiện (có cả chat_id và username)
    c_ok = Customer(
        name="JOKER_DAILY_REPORT",
        telegram_chat_id="70001001",
        telegram_username="joker_client",
        public_sheet_url="https://docs.google.com/spreadsheets/d/PUBLIC_JOKER_FIXTURE/edit#gid=5",
        is_active=True,
    )
    # Khách thiếu username -> phải bỏ qua
    c_no_user = Customer(
        name="NO_USER",
        telegram_chat_id="70001002",
        telegram_username=None,
        is_active=True,
    )
    # Khách thiếu chat_id -> phải bỏ qua
    c_no_chat = Customer(
        name="NO_CHAT",
        telegram_chat_id=None,
        telegram_username="no_chat_user",
        is_active=True,
    )
    db.add_all([c_ok, c_no_user, c_no_chat])
    db.flush()

    src = SheetReportSource(
        period="2026-11",
        spreadsheet_id="1AbCdEfGhIjKlMnOpQrStUvWxYz",
        name="Báo cáo 11/2026",
        mapping_version="v1",
        mapping_config={},
        active=True,
        sync_enabled=False,
    )
    db.add(src)
    db.flush()

    snap = SheetReportSnapshot(
        source_id=src.id,
        read_at=now_utc,
        mapping_version="v1",
        mapping_config={},
        quality="READY",
        report={
            "status": "READY",
            "customers": [
                {
                    "sheet_id": 987654,
                    "source_sheet": "JOKER_DAILY_REPORT",
                    "tab_source_totals": {
                        "spend_vnd": {"value": "15000000"},
                        "current_balance": {"value": "5200000"},
                    },
                    "daily": [
                        {
                            "business_date": "2026-11-29",
                            "spend_by_currency": {"VND": "1250000"},
                        }
                    ],
                }
            ],
        },
    )
    db.add(snap)
    db.add(
        SheetReportCustomerLink(
            source_id=src.id,
            sheet_id=987654,
            source_title="JOKER_DAILY_REPORT",
            customer_id=c_ok.id,
            active=True,
        )
    )
    save_telegram_daily_report_config(db, enabled=True, send_time="09:30", min_updated_ratio_pct=0)
    db.commit()

    # D-124: số liệu lấy từ Sheet khách xem (public_sheet_url), không phải snapshot nội bộ ở trên
    from app.services import customer_sheets
    monkeypatch.setattr(customer_sheets, "read_customer_public_month_tab",
                        lambda customer, *, period, connector=None: {"tab": snap.report["customers"][0]})
    monkeypatch.setattr(customer_sheets, "prefetch_direct_sheet_tabs", lambda *a, **kw: {"workbooks": 0, "tabs": 0})

    # 1. Kiểm tra trích xuất 5 trường & format HTML
    data = build_customer_daily_report(db, c_ok, now=now_utc, sync_sheet=False)
    assert data["customer_name"] == "JOKER_DAILY_REPORT"
    assert data["month_spend"] == "15,000,000 đ"
    assert data["month_balance"] == "5,200,000 đ"
    assert data["yesterday_date"] == "29/11/2026"
    assert data["yesterday_spend"] == "1,250,000 đ"
    assert data["sheet_url"] == "https://docs.google.com/spreadsheets/d/PUBLIC_JOKER_FIXTURE/edit#gid=5"

    msg_html = format_customer_daily_report_html(data)
    assert "JOKER_DAILY_REPORT" in msg_html
    assert "15,000,000 đ" in msg_html
    assert "5,200,000 đ" in msg_html
    assert "29/11/2026" in msg_html
    assert "1,250,000 đ" in msg_html
    assert "1AbCdEfGhIjKlMnOpQrStUvWxYz" not in msg_html
    assert "Mở Google Sheet" in msg_html

    # 2. Chạy job lần 1 -> gửi 1 tin duy nhất cho c_ok, bỏ qua c_no_user và c_no_chat
    tg = TelegramBotConnector(bot_token="x", admin_chat_id="1000", allowed_chat_ids=["1000"], use_mock=True)
    res1 = run_daily_customer_report_job(db, notifier=tg, now=now_utc, sync_sheet=False)
    assert res1["status"] == "completed"
    assert res1["eligible"] == 1
    assert res1["queued"] == 1
    assert res1["sent"] == 1
    to_customers = [m for m in tg.sent_messages if m["chat_id"] != "1000"]  # chat 1000 = Admin: nhận thêm tổng kết (D-126)
    assert len(to_customers) == 1
    assert to_customers[0]["chat_id"] == "70001001"
    assert to_customers[0]["parse_mode"] == "HTML"

    # 3. Chạy job lần 2 trong cùng ngày -> idempotency chặn gửi trùng
    res2 = run_daily_customer_report_job(db, notifier=tg, now=now_utc, sync_sheet=False)
    assert res2["queued"] == 0
    assert res2["sent"] == 0
    assert res2["skipped_duplicate"] == 1
    assert len([m for m in tg.sent_messages if m["chat_id"] != "1000"]) == 1
    outbox_count = db.scalar(select(func.count(TelegramOutbox.id)).where(TelegramOutbox.chat_id == "70001001"))
    assert outbox_count == 1
