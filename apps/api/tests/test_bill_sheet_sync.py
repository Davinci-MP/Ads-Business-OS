"""D-112: tỉ giá USDT + tự ghi dòng lên Sheet khách xem. Google Sheets được giả lập hoàn toàn, không gọi mạng."""
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1.telegram_bot import router as telegram_router
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.prepaid import ClientBalance
from app.models.staff import StaffUser
from app.models.telegram import TelegramBotConfig, TopupSubmission
from app.services import customer_sheet_bill_sync as sync
from app.services import telegram_bill_ai as bill_ai

SID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
INTERNAL_SID = "1ZzYyXxWwVvUuTtSsRrQqPpOoNnMm9876543210"
HEADER = [["", "", "", "", "", "", "", "", "", "NS NHẬN", "", ""],
          [],
          ["Ngày", "", "", "", "", "", "", "", "", "USDT", "VNĐ", "Tỉ giá"]]


class FakeSheets:
    def __init__(self, tabs=None, header=None, data=None, fail_on=None):
        self.tabs = tabs if tabs is not None else [{"sheet_id": 11, "title": "NIKA T11", "hidden": False},
                                                    {"sheet_id": 12, "title": "NIKA T12", "hidden": False}]
        self.header, self.data, self.fail_on = header if header is not None else HEADER, data or [], fail_on
        self.writes, self.reads = [], []

    def _maybe_fail(self, op):
        if self.fail_on and self.fail_on[0] == op:
            raise self.fail_on[1]

    def list_tabs(self, sid):
        self._maybe_fail("list")
        return self.tabs

    def get_values(self, sid, rng):
        self.reads.append((sid, rng))
        return self.header if rng.endswith("A1:P10") else self.data

    def batch_update(self, sid, updates):
        self._maybe_fail("write")
        self.writes.append((sid, updates))


def cells(fake):
    return {u["range"].split("!")[1]: u["values"][0][0] for _, ups in fake.writes for u in ups}


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "bill-sheet-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "customer_sheets_writes_enabled", True)
    monkeypatch.setattr(settings, "allow_prepaid_writes", True)
    admin = StaffUser(username="sheet-admin", role="ADMIN", password_hash="fixture", is_active=True)
    staff = StaffUser(username="sheet-staff", role="STAFF_OPS", password_hash="fixture", is_active=True)
    cust = Customer(name="NIKA", public_sheet_url=f"https://docs.google.com/spreadsheets/d/{SID}/edit#gid=12",
                    internal_sheet_url=f"https://docs.google.com/spreadsheets/d/{INTERNAL_SID}/edit#gid=5")
    db.add_all([admin, staff, cust, TelegramBotConfig(admin_chat_id="900", is_active=True)])
    db.commit()
    app = FastAPI()
    app.include_router(telegram_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    return SimpleNamespace(db=db, admin=admin, staff=staff, customer=cust, client=TestClient(app),
                           auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def pending(ctx, mid=1, amount="400", currency="USDT"):
    sub = TopupSubmission(group_chat_id="-1001", telegram_message_id=mid, status="PENDING", source="AI_GROUP",
                          amount=Decimal(amount), currency=currency, ai_amount=Decimal(amount), ai_currency=currency)
    ctx.db.add(sub)
    ctx.db.commit()
    return sub


def approve(ctx, sub, **body):
    return ctx.client.post(f"/api/v1/telegram/topup-submissions/{sub.id}/review", headers=ctx.auth(ctx.admin),
                           json={"approve": True, "customer_id": ctx.customer.id, **body})


def use_fake(monkeypatch, fake):
    monkeypatch.setattr(sync, "GoogleSheetsClient", lambda *a, **k: fake)


# ---- Decimal

def test_usdt_conversion_is_decimal_half_up_without_float_error():
    assert bill_ai.convert_usdt_to_vnd("400", "26200") == (Decimal("26200.000000"), Decimal("10480000"))
    assert bill_ai.convert_usdt_to_vnd("0.1", "26199.5")[1] == Decimal("2620")  # 2619.95 → 2620
    assert bill_ai.convert_usdt_to_vnd("0.3", "3")[1] == Decimal("1")  # 0.9 → 1, không phải 0.8999..
    assert bill_ai.convert_usdt_to_vnd("1.5", "1")[1] == Decimal("2")  # ROUND_HALF_UP, không phải banker's
    for bad in ("0", "-5", "abc", "NaN", "Infinity"):
        with pytest.raises(ValueError):
            bill_ai.parse_exchange_rate(bad)


def test_review_rejects_non_positive_rate_and_json_numbers_are_exact(ctx):
    sub = pending(ctx)
    assert approve(ctx, sub, exchange_rate="0").status_code == 422
    assert approve(ctx, sub, exchange_rate="-1").status_code == 422
    assert sync._dumps({"v": [Decimal("26200.5"), Decimal("400.000000")]}) == '{"v": [26200.5, 400.000000]}'


# ---- ghi Sheet

def test_usdt_bill_skips_filled_row_and_writes_first_empty_row(ctx, monkeypatch):
    fake = FakeSheets(data=[["1000", "=J4*L4", "26200"]])
    use_fake(monkeypatch, fake)
    sub = pending(ctx)
    res = approve(ctx, sub, exchange_rate="26200")
    assert res.status_code == 200, res.text
    assert res.json()["sheet_sync"]["status"] == "SYNCED", res.json()["sheet_sync"]
    assert cells(fake) == {"J5": Decimal("400.000000"), "L5": Decimal("26200.000000"), "K5": "=J5*L5"}
    assert fake.writes[0][0] == SID
    ctx.db.expire_all()
    sub = ctx.db.get(TopupSubmission, sub.id)
    assert (sub.status, sub.exchange_rate, sub.converted_vnd_amount) == ("APPROVED", Decimal("26200"), Decimal("10480000"))
    assert (sub.sheet_sync_status, sub.sheet_tab_name, sub.sheet_row) == ("SYNCED", "NIKA T12", 5)
    assert ctx.db.scalar(select(ClientBalance.amount).where(ClientBalance.currency == "USDT")) == Decimal("400")
    assert "TOPUP_BILL_SHEET_SYNCED" in [a.action for a in ctx.db.scalars(select(AuditLog))]
    assert {r[0] for r in fake.reads} | {w[0] for w in fake.writes} == {SID}  # chỉ đọc/ghi Sheet khách xem
    assert INTERNAL_SID not in json.dumps(fake.writes, default=str)


def test_usdt_bill_writes_value_in_k_when_previous_row_has_no_multiply_formula(ctx, monkeypatch):
    fake = FakeSheets(data=[["1000", "26200000", "26200"]])
    use_fake(monkeypatch, fake)
    approve(ctx, pending(ctx), exchange_rate="26200")
    assert cells(fake)["K5"] == Decimal("10480000")


def test_existing_k_formula_is_kept(ctx, monkeypatch):
    fake = FakeSheets(data=[["1000", "=J4*L4", "26200"], ["", "=J5*L5", ""]])
    use_fake(monkeypatch, fake)
    approve(ctx, pending(ctx), exchange_rate="26200")
    assert set(cells(fake)) == {"J5", "L5"}  # K5 đã có công thức, không ghi đè


def test_vnd_bill_writes_only_k(ctx, monkeypatch):
    fake = FakeSheets(data=[["1000", "=J4*L4", "26200"]])
    use_fake(monkeypatch, fake)
    sub = pending(ctx, amount="1500000", currency="VND")
    res = approve(ctx, sub)
    assert res.json()["sheet_sync"]["status"] == "SYNCED"
    assert cells(fake) == {"K5": Decimal("1500000.000000")}
    assert ctx.db.get(TopupSubmission, sub.id).exchange_rate is None


def test_vnd_bill_does_not_use_prefilled_formula_row(ctx, monkeypatch):
    fake = FakeSheets(data=[["", "=J4*L4", ""]])
    use_fake(monkeypatch, fake)
    approve(ctx, pending(ctx, amount="1500000", currency="VND"))
    assert set(cells(fake)) == {"K5"}  # dòng 4 có công thức K nên bỏ qua


def test_already_synced_bill_is_not_written_twice(ctx, monkeypatch):
    fake = FakeSheets()
    use_fake(monkeypatch, fake)
    sub = pending(ctx)
    approve(ctx, sub, exchange_rate="26200")
    assert len(fake.writes) == 1
    res = ctx.client.post(f"/api/v1/telegram/topup-submissions/{sub.id}/retry-sheet", headers=ctx.auth(ctx.admin), json={})
    assert res.status_code == 200 and res.json()["sheet_sync"]["status"] == "SYNCED"
    assert len(fake.writes) == 1


def test_missing_header_fails_safely_and_keeps_approval(ctx, monkeypatch):
    fake = FakeSheets(header=[["a", "b"], ["x"]])
    use_fake(monkeypatch, fake)
    sub = pending(ctx)
    res = approve(ctx, sub, exchange_rate="26200")
    assert res.status_code == 200 and res.json()["status"] == "APPROVED"
    assert res.json()["sheet_sync"]["status"] == "FAILED" and "tiêu đề" in res.json()["sheet_sync"]["message"]
    assert fake.writes == []
    ctx.db.expire_all()
    sub = ctx.db.get(TopupSubmission, sub.id)
    assert (sub.status, sub.sheet_sync_status) == ("APPROVED", "FAILED") and sub.ledger_transaction_id
    assert ctx.db.scalar(select(ClientBalance.amount).where(ClientBalance.currency == "USDT")) == Decimal("400")


def test_google_403_gives_editor_message_then_retry_succeeds(ctx, monkeypatch):
    fake = FakeSheets(fail_on=("write", sync._http_error(403)))
    use_fake(monkeypatch, fake)
    sub = pending(ctx)
    res = approve(ctx, sub, exchange_rate="26200")
    msg = res.json()["sheet_sync"]["message"]
    assert res.json()["sheet_sync"]["status"] == "FAILED" and "Người chỉnh sửa (Editor)" in msg and "Service Account" in msg
    fake.fail_on = None
    retry = ctx.client.post(f"/api/v1/telegram/topup-submissions/{sub.id}/retry-sheet", headers=ctx.auth(ctx.admin), json={})
    assert retry.json()["sheet_sync"]["status"] == "SYNCED"
    ctx.db.expire_all()
    assert ctx.db.get(TopupSubmission, sub.id).sheet_sync_error is None


def test_google_429_503_and_unexpected_errors_are_failed_not_raised(ctx, monkeypatch):
    for code in (429, 503):
        assert "quá tải" in sync._http_error(code).message
    use_fake(monkeypatch, FakeSheets(fail_on=("list", RuntimeError("boom"))))
    res = approve(ctx, pending(ctx), exchange_rate="26200")
    assert res.status_code == 200 and res.json()["sheet_sync"]["status"] == "FAILED"


def test_usdt_without_rate_is_skipped_then_retry_with_rate_writes(ctx, monkeypatch):
    fake = FakeSheets()
    use_fake(monkeypatch, fake)
    sub = pending(ctx)
    res = approve(ctx, sub)
    assert res.json()["sheet_sync"]["status"] == "SKIPPED" and fake.writes == []
    retry = ctx.client.post(f"/api/v1/telegram/topup-submissions/{sub.id}/retry-sheet", headers=ctx.auth(ctx.admin),
                            json={"exchange_rate": "26000"})
    assert retry.json()["sheet_sync"]["status"] == "SYNCED"
    ctx.db.expire_all()
    assert ctx.db.get(TopupSubmission, sub.id).converted_vnd_amount == Decimal("10400000")


def test_writes_disabled_outside_production_is_skipped(ctx, monkeypatch):
    fake = FakeSheets()
    use_fake(monkeypatch, fake)
    monkeypatch.setattr(settings, "customer_sheets_writes_enabled", False)
    res = approve(ctx, pending(ctx), exchange_rate="26200")
    assert res.json()["sheet_sync"]["status"] == "SKIPPED" and fake.writes == []


def test_never_writes_internal_sheet(ctx, monkeypatch):
    fake = FakeSheets(tabs=[{"sheet_id": 5, "title": "NIKA T12", "hidden": False}])
    use_fake(monkeypatch, fake)
    ctx.customer.public_sheet_url = f"https://docs.google.com/spreadsheets/d/{INTERNAL_SID}/edit#gid=5"
    ctx.db.commit()
    res = approve(ctx, pending(ctx), exchange_rate="26200")
    assert res.json()["sheet_sync"]["status"] == "FAILED" and "nội bộ" in res.json()["sheet_sync"]["message"]
    assert fake.writes == []


def test_customer_without_public_sheet_fails_clearly(ctx, monkeypatch):
    use_fake(monkeypatch, FakeSheets())
    ctx.customer.public_sheet_url = None
    ctx.db.commit()
    res = approve(ctx, pending(ctx), exchange_rate="26200")
    assert res.json()["sheet_sync"]["status"] == "FAILED" and "chưa có link Sheet khách xem" in res.json()["sheet_sync"]["message"]


def test_pick_month_tab_prefers_month_over_link_gid():
    tabs = [{"sheet_id": 1, "title": "T11/2026", "hidden": False}, {"sheet_id": 2, "title": "T12/2026", "hidden": False},
            {"sheet_id": 3, "title": "NIKA T12", "hidden": False}, {"sheet_id": 4, "title": "T12/2026 ẩn", "hidden": True}]
    assert sync.pick_month_tab(tabs, "NIKA", 12, 2026, 1)["sheet_id"] == 3  # đúng tháng + khớp tên khách thắng gid cũ
    assert sync.pick_month_tab(tabs[:2], "BOWL", 12, 2026, 1)["sheet_id"] == 2
    assert sync.pick_month_tab(tabs[:2], "BOWL", 12, 2026, 2)["sheet_id"] == 2
    assert sync.pick_month_tab(tabs[:2], "BOWL", 1, 2027, 1)["sheet_id"] == 1  # không có tab tháng → tab trong link


def test_retry_endpoint_staff_403_and_pending_409(ctx, monkeypatch):
    use_fake(monkeypatch, FakeSheets())
    sub = pending(ctx)
    url = f"/api/v1/telegram/topup-submissions/{sub.id}/retry-sheet"
    assert ctx.client.post(url, headers=ctx.auth(ctx.staff), json={}).status_code == 403
    assert ctx.client.post(url, headers=ctx.auth(ctx.admin), json={}).status_code == 409
    assert ctx.client.post("/api/v1/telegram/topup-submissions/9999/retry-sheet", headers=ctx.auth(ctx.admin), json={}).status_code == 404


def test_list_exposes_sheet_fields(ctx, monkeypatch):
    use_fake(monkeypatch, FakeSheets())
    sub = pending(ctx)
    approve(ctx, sub, exchange_rate="26200")
    row = ctx.client.get("/api/v1/telegram/topup-submissions?source=AI_GROUP&status=APPROVED", headers=ctx.auth(ctx.admin)).json()[0]
    assert row["sheet_sync_status"] == "SYNCED" and row["sheet_row"] == 4 and row["exchange_rate"] == "26200.000000"
    assert row["converted_vnd_amount"] == "10480000"
