"""HTTP 500 /sheet-report-sources/year-summary: ô amount_vnd/amount_usdt của khoản nhận không phải số."""
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base
from app.models.customer import Customer
from app.models.sheet_reports import SheetReportSnapshot, SheetReportSource
from app.services.sheet_year_summary import build_year_summary, compute_daily_profit_breakdown


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'ys.db').as_posix()}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


def _seed(db, deposits, daily_extra=None):
    db.add(Customer(name="ALICE", fee_rate=Decimal("0.05"), is_active=True))
    source = SheetReportSource(period="2026-10", spreadsheet_id="s", name="Oct", mapping_version="v1",
                               mapping_config={}, active=True, sync_enabled=True)
    db.add(source)
    db.flush()
    daily = [{"business_date": "2026-10-15", "spend_vnd": "20000000",
              "fee_by_currency": {"VND": "1000000"}, "billing_by_currency": {"VND": "21000000"}}]
    daily += daily_extra or []
    report = {"status": "VALID", "customers": [{"source_sheet": "ALICE", "sheet_id": 1, "daily": daily,
              "deposits": deposits, "source_rows": []}],
              "all_customer_totals": {"metrics": {}}}
    db.add(SheetReportSnapshot(source_id=source.id, read_at=datetime.now(timezone.utc), mapping_version="v1",
                               mapping_config={}, quality="FULL", report=report))
    db.commit()


def _dep(vnd, usdt="100", kind="RECEIPT"):
    return {"business_date": "2026-10-15", "amount_vnd": vnd, "amount_usdt": usdt, "kind": kind, "included": True}


@pytest.mark.parametrize("bad", [None, "", "#VALUE!", "abc"])
def test_daily_breakdown_skips_invalid_amount_vnd_and_keeps_valid_rows(db, bad):
    _seed(db, [_dep("25000000"), _dep(bad), _dep("5000000", usdt="50")])
    result = compute_daily_profit_breakdown(db, 2026, "current", "10", "2026-10-15")
    day = next(d for d in result["daily_breakdown"] if d["date"] == "2026-10-15")
    assert day["budget_deposits_vnd"] == "30000000"
    assert day["usdt_net"] == "250.00"  # 100 + 100 + 50: USDT của dòng lỗi VND vẫn hợp lệ
    client = result["client_daily_breakdown"][0]
    assert client["budget_deposits_vnd"] == "30000000"
    if bad in (None, ""):
        assert result["invalid_amounts"] == []
    else:
        assert len(result["invalid_amounts"]) == 1  # cùng một ô, đã gộp trùng
        assert all("amount_vnd" in x for x in result["invalid_amounts"])


@pytest.mark.parametrize("bad", ["#VALUE!", "abc"])
def test_invalid_amount_usdt_and_refund_sign(db, bad):
    _seed(db, [_dep("1000000", usdt=bad), _dep("2000000", usdt="30", kind="REFUND"), _dep("3000000", usdt="80")])
    result = compute_daily_profit_breakdown(db, 2026, "current", "10", "2026-10-15")
    day = next(d for d in result["daily_breakdown"] if d["date"] == "2026-10-15")
    assert day["usdt_net"] == "50.00"  # 80 - 30, ô lỗi bị bỏ qua
    assert day["budget_deposits_vnd"] == "6000000"
    assert any("amount_usdt" in x for x in result["invalid_amounts"])


def test_invalid_spend_and_fee_cells_do_not_crash(db):
    _seed(db, [], daily_extra=[{"business_date": "2026-10-16", "spend_vnd": "#VALUE!",
                                "fee_by_currency": {"VND": "abc"}}])
    result = compute_daily_profit_breakdown(db, 2026, "current", "10", "2026-10-16")
    day = next(d for d in result["daily_breakdown"] if d["date"] == "2026-10-16")
    assert day["fee"] is None  # phí lỗi → không bịa, không ghi 0
    assert result["invalid_amounts"]


def test_build_year_summary_returns_payload_not_500(db):
    _seed(db, [_dep("#VALUE!"), _dep("abc", usdt=""), _dep("25000000")])
    summary = build_year_summary(db, 2026, basis="current", scope="day", month="10", date="2026-10-15")
    assert summary["daily_summary"]["total_month_deposits"] == "25000000"
    assert summary["invalid_amounts"]
