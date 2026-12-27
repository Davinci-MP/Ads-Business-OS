"""API and cron use the same report eligibility (D-124: only public_sheet_url), without reading Sheets to decide."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.connectors.sheets import SheetsAuthError
from app.connectors.telegram import TelegramBotConnector
from app.models import AuditLog, Customer
from app.models.finance import TelegramOutbox
from app.models.sheet_reports import SheetReportCustomerLink, SheetReportSource
from app.services import customer_sheets, daily_customer_report as reports
from app.services.app_settings import save_telegram_daily_report_config
from test_staff_dashboard_rbac import headers, workspace  # noqa: F401

URL = "https://docs.google.com/spreadsheets/d/REPORT_FIXTURE/edit#gid=123"


@pytest.fixture
def ctx(workspace, monkeypatch):  # noqa: F811
    w = workspace
    monkeypatch.setattr(reports.logger, "disabled", False)
    monkeypatch.setattr(reports.logger, "propagate", True)
    for customer in w.customers:
        customer.is_active = False
    save_telegram_daily_report_config(w.db, enabled=True, send_time="00:00", min_updated_ratio_pct=0)
    monkeypatch.setattr(customer_sheets, "read_customer_public_month_tab",
                        lambda *a, **kw: pytest.fail("Eligibility/skip must not read Sheets"))
    monkeypatch.setattr(customer_sheets, "prefetch_direct_sheet_tabs", lambda *a, **kw: {"workbooks": 0, "tabs": 0})
    w.db.commit()
    return w


def customer(db, **kwargs):
    fields = {"telegram_chat_id": "70001001", "telegram_username": "fixture_user", **kwargs}
    row = Customer(name=f"Report fixture {uuid4().hex[:8]}", **fields)
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("fields", [{}, {"public_sheet_url": "  ", "sheet_url": "\t"},
                                     {"internal_sheet_url": URL}, {"sheet_url": URL}])
def test_unlinked_customer_is_excluded_and_cron_skips_silently(ctx, monkeypatch, caplog, fields):
    w = ctx
    row = customer(w.db, **fields)
    response = w.client.get("/api/v1/telegram/daily-report/config", headers=headers(w.owner))
    assert response.status_code == 200
    assert response.json()["eligible_customers"] == []
    monkeypatch.setattr(reports, "build_customer_daily_report", lambda *a, **kw: pytest.fail("Must skip rendering"))
    tg = TelegramBotConnector(use_mock=True)
    with caplog.at_level("WARNING"):
        result = reports.run_daily_customer_report_job(w.db, notifier=tg, sync_sheet=True)
    assert result["status"] == "completed"
    assert result["eligible"] == result["queued"] == result["sent"] == 0
    assert result["no_sheet"] == 1  # D-124: ghi rõ NO_SHEET, không gửi số từ Sheet nội bộ/sheet_url
    no_sheet = list(w.db.scalars(select(AuditLog).where(AuditLog.action == reports.DAILY_REPORT_SKIPPED_ACTION)))
    assert [r.detail["reason"] for r in no_sheet] == ["NO_SHEET"]
    assert tg.sent_messages == [] and not caplog.records
    assert not list(w.db.scalars(select(TelegramOutbox)))
    assert not list(w.db.scalars(select(AuditLog).where(AuditLog.action == reports.DAILY_REPORT_AUDIT_ACTION)))
    assert reports.eligible_customers(w.db) == []


@pytest.mark.parametrize("fields", [{"public_sheet_url": URL}, {"public_sheet_url": URL, "sheet_url": "https://x/other"}])
def test_config_includes_direct_links_without_testing_read_access(ctx, fields):
    w = ctx
    row = customer(w.db, **fields)
    response = w.client.get("/api/v1/telegram/daily-report/config", headers=headers(w.owner))
    assert response.status_code == 200
    (item,) = response.json()["eligible_customers"]
    assert item["id"] == row.id and item["sheet_view_url"] == URL
    assert item["missing_sheet_link"] is False


def test_active_source_customer_mapping_no_longer_makes_customer_eligible(ctx):
    """D-124: link trong snapshot/Sheet nội bộ KHÔNG đủ để gửi báo cáo khách; cần public_sheet_url."""
    w = ctx
    row = customer(w.db)
    source = SheetReportSource(period=datetime.now(reports.VN_TZ).strftime("%Y-%m"),
                               spreadsheet_id="INTERNAL_SOURCE_FIXTURE", name="Report source", mapping_version="v1",
                               mapping_config={}, active=True)
    w.db.add(source); w.db.flush()
    w.db.add(SheetReportCustomerLink(source_id=source.id, customer_id=row.id, sheet_id=123, source_title="Fixture", active=True))
    w.db.commit()
    response = w.client.get("/api/v1/telegram/daily-report/config", headers=headers(w.owner))
    assert response.json()["eligible_customers"] == [] and "INTERNAL_SOURCE_FIXTURE" not in response.text
    assert reports.eligible_customers(w.db) == []
    assert [c.id for c in reports.customers_without_public_sheet(w.db)] == [row.id]


def test_sheet_read_error_is_not_reported_as_stale_and_admin_gets_error_notice_once(ctx, monkeypatch, caplog):
    w = ctx
    linked = customer(w.db, public_sheet_url=URL)
    customer(w.db)  # no link: must not be rendered/sent or warned about

    def denied(*a, **kw):
        raise SheetsAuthError("Fixture access denied")

    monkeypatch.setattr(customer_sheets, "read_customer_public_month_tab", denied)
    tg = TelegramBotConnector(use_mock=True, admin_chat_id="1000")
    with caplog.at_level("WARNING"):
        result = reports.run_daily_customer_report_job(w.db, notifier=tg, now=datetime.now(timezone.utc))
    # D-124: lỗi đọc ≠ chưa cập nhật → khách không nhận số cũ; Admin nhận tin LỖI ĐỌC riêng (không phải "CHƯA CẬP NHẬT")
    assert result["eligible"] == 1 and result["sent"] == 0 and result["waiting"] == 1
    assert result["admin_notified"] is False and result["read_error_notified"] is True
    notices = [m for m in tg.sent_messages if not m["text"].startswith("Báo cáo chi tiêu ngày")]  # D-126 chốt 17:00 theo giờ thật
    assert [m["chat_id"] for m in notices] == ["1000"]
    text = notices[0]["text"]
    assert "LỖI ĐỌC SHEET" in text and "CHƯA CẬP NHẬT" not in text and linked.name in text and "Service Account" in text
    assert len([r for r in caplog.records if f"{linked.id}" in r.message]) == 1


@pytest.mark.parametrize("fields", [{"telegram_chat_id": None}, {"telegram_username": None}, {"is_active": False}])
def test_sheet_link_does_not_bypass_telegram_or_active_checks(ctx, fields):
    w = ctx
    customer(w.db, public_sheet_url=URL, **fields)
    assert reports.eligible_customers(w.db) == []
