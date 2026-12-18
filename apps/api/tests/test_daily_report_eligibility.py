"""API and cron use the same report eligibility, without reading Sheets to decide."""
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
    save_telegram_daily_report_config(w.db, enabled=True, send_time="00:00")
    monkeypatch.setattr(customer_sheets, "read_customer_direct_sheet_tab",
                        lambda *a, **kw: pytest.fail("Eligibility/skip must not read Sheets"))
    w.db.commit()
    return w


def customer(db, **kwargs):
    fields = {"telegram_chat_id": "70001001", "telegram_username": "fixture_user", **kwargs}
    row = Customer(name=f"Report fixture {uuid4().hex[:8]}", **fields)
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("fields", [{}, {"public_sheet_url": "  ", "sheet_url": "\t"},
                                     {"internal_sheet_url": URL}])
def test_unlinked_customer_is_excluded_and_cron_skips_silently(ctx, monkeypatch, caplog, fields):
    w = ctx
    row = customer(w.db, **fields)
    response = w.client.get("/api/v1/telegram/daily-report/config", headers=headers(w.owner))
    assert response.status_code == 200
    assert response.json()["eligible_customers"] == []
    monkeypatch.setattr(reports, "build_customer_daily_report", lambda *a, **kw: pytest.fail("Must skip rendering"))
    monkeypatch.setattr(reports, "sync_source", lambda *a, **kw: pytest.fail("No source sync for empty recipients"))
    tg = TelegramBotConnector(use_mock=True)
    with caplog.at_level("WARNING"):
        result = reports.run_daily_customer_report_job(w.db, notifier=tg, sync_sheet=True)
    assert result["status"] == "completed"
    assert result["eligible"] == result["queued"] == result["sent"] == 0
    assert tg.sent_messages == [] and not caplog.records
    assert not list(w.db.scalars(select(TelegramOutbox)))
    assert not list(w.db.scalars(select(AuditLog).where(AuditLog.action == reports.DAILY_REPORT_AUDIT_ACTION)))
    assert reports.eligible_customers(w.db) == []


@pytest.mark.parametrize("fields", [{"public_sheet_url": URL}, {"sheet_url": URL},
                                     {"public_sheet_url": "  ", "sheet_url": URL}])
def test_config_includes_direct_links_without_testing_read_access(ctx, fields):
    w = ctx
    row = customer(w.db, **fields)
    response = w.client.get("/api/v1/telegram/daily-report/config", headers=headers(w.owner))
    assert response.status_code == 200
    (item,) = response.json()["eligible_customers"]
    assert item["id"] == row.id and item["sheet_view_url"] == URL
    assert item["missing_sheet_link"] is False


def test_active_source_customer_mapping_is_a_sheet_link_without_exposing_internal_url(ctx):
    w = ctx
    row = customer(w.db)
    source = SheetReportSource(period=datetime.now(reports.VN_TZ).strftime("%Y-%m"),
                               spreadsheet_id="INTERNAL_SOURCE_FIXTURE", name="Report source", mapping_version="v1",
                               mapping_config={}, active=True)
    w.db.add(source); w.db.flush()
    link = SheetReportCustomerLink(source_id=source.id, customer_id=row.id, sheet_id=123,
                                   source_title="Fixture", active=True)
    w.db.add(link); w.db.commit()
    response = w.client.get("/api/v1/telegram/daily-report/config", headers=headers(w.owner))
    (item,) = response.json()["eligible_customers"]
    assert item["id"] == row.id and item["missing_sheet_link"] is False
    assert item["sheet_view_url"] is None and "INTERNAL_SOURCE_FIXTURE" not in response.text
    link.active = False; w.db.commit()
    assert reports.eligible_customers(w.db) == []


def test_sheet_read_error_defers_customer_and_is_reported_once_to_admin(ctx, monkeypatch, caplog):
    w = ctx
    linked = customer(w.db, public_sheet_url=URL)
    customer(w.db)  # no link: must not be rendered/sent or warned about

    def denied(*a, **kw):
        raise SheetsAuthError("Fixture access denied")

    monkeypatch.setattr(customer_sheets, "read_customer_direct_sheet_tab", denied)
    tg = TelegramBotConnector(use_mock=True, admin_chat_id="1000")
    with caplog.at_level("WARNING"):
        result = reports.run_daily_customer_report_job(w.db, notifier=tg, now=datetime.now(timezone.utc))
    # D-120: không có số liệu hôm qua → hoãn, khách không nhận số cũ/lỗi; Admin nhận 1 tin gom
    assert result["eligible"] == 1 and result["sent"] == 0 and result["waiting"] == 1
    assert [m["chat_id"] for m in tg.sent_messages] == ["1000"]
    assert linked.name in tg.sent_messages[0]["text"]
    assert len(caplog.records) == 1 and f"{linked.id}" in caplog.records[0].message


@pytest.mark.parametrize("fields", [{"telegram_chat_id": None}, {"telegram_username": None}, {"is_active": False}])
def test_sheet_link_does_not_bypass_telegram_or_active_checks(ctx, fields):
    w = ctx
    customer(w.db, public_sheet_url=URL, **fields)
    assert reports.eligible_customers(w.db) == []
