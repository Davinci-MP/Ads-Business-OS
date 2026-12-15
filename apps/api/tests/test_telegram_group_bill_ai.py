"""D-099: thu thập thụ động mọi nhóm + AI bóc bill vào hàng đợi duyệt; không tự cộng số dư, không phản hồi vào nhóm."""
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1.telegram_bot import router as telegram_router
from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.core.security import create_access_token
from app.db import get_db
from app.models.customer import Customer
from app.models.finance import AuditLog
from app.models.prepaid import ClientBalance, LedgerTransaction
from app.models.staff import StaffMember, StaffUser
from app.models.telegram import TelegramBotConfig, TelegramGroup, TelegramMessage, TopupSubmission
from app.services import telegram_bill_ai as bill_ai
from app.services.ai.tools.base import ToolContext
from app.services.telegram_bot import TelegramBotAgent
from app.services.telegram_group_history import read_group_history

NOW = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)
UNLINKED, LINKED = "-100810001", "-100810002"
JPEG = b"\xff\xd8\xff\xe0" + b"fixture-bill-image"
BILL = {"is_bill": True, "amount": "1500000", "currency": "VND", "bank_or_wallet": "Vietcombank",
        "transaction_ref": "FT26348 0001", "transfer_content": "NAP Allowed", "confidence": 0.93, "summary": "CK 1.5tr"}


class FakeVision:
    def __init__(self, *results):
        self.results, self.calls, self.contexts = list(results), [], []

    def analyze(self, *, image, mime, text, context=None):
        self.calls.append((image, mime, text))
        self.contexts.append(context)
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


def photo_update(mid, gid=UNLINKED, *, caption="", sender=555, kind="photo", file_id=None):
    msg = {"message_id": mid, "date": int(NOW.timestamp()), "chat": {"id": int(gid), "type": "supergroup", "title": f"Nhóm {gid}"},
           "from": {"id": sender, "first_name": "Khách", "username": f"u{sender}"}}
    if caption:
        msg["caption"] = caption
    if kind == "photo":
        msg["photo"] = [{"file_id": "small"}, {"file_id": file_id or f"photo-{mid}"}]
    else:
        msg["document"] = {"file_id": file_id or f"doc-{mid}", "mime_type": "image/png" if kind == "document" else "application/pdf"}
    return {"update_id": 9000 + mid, "message": msg}


@pytest.fixture
def ctx(isolated_db, monkeypatch):
    db = isolated_db
    monkeypatch.setattr(settings, "staff_auth_secret", "bill-ai-fixture-signing-key")
    monkeypatch.setattr(settings, "app_env", "local")
    monkeypatch.setattr(settings, "telegram_ai_bill_admin_notify", False)
    admin = StaffUser(username="bill-admin", role="ADMIN", password_hash="fixture", is_active=True)
    staff = StaffUser(username="bill-staff", role="STAFF_OPS", password_hash="fixture", is_active=True)
    db.add_all([admin, staff])
    db.flush()
    customer = Customer(name="Allowed", telegram_chat_id="888", group_chat_id=LINKED)
    other = Customer(name="Other", telegram_chat_id="999")
    db.add_all([customer, other])
    db.flush()
    staff.assigned_customer_ids = [customer.id]
    db.add(StaffMember(name="Bill staff", user_id=staff.id, telegram_chat_id="777"))
    db.add(TelegramBotConfig(admin_chat_id="900", is_active=True))
    db.commit()
    connector = TelegramBotConnector(use_mock=True, admin_chat_id="900", allowed_chat_ids=["900", "777"])
    connector.mock_files = {}
    app = FastAPI()
    app.include_router(telegram_router, prefix="/api/v1")
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr("app.api.v1.telegram_bot.get_configured_telegram_connector", lambda _db: connector)
    monkeypatch.setattr("app.services.telegram_bot.get_configured_telegram_connector", lambda _db: connector)
    return SimpleNamespace(
        db=db, admin=admin, staff=staff, customer=customer, other=other, connector=connector,
        agent=TelegramBotAgent(telegram_connector=connector), client=TestClient(app),
        auth=lambda u: {"Authorization": f"Bearer {create_access_token(u.id, token_version=u.token_version)}"})


def ingest(ctx, update):
    ctx.agent.process_update(ctx.db, update)


def scan(ctx, vision, **kw):
    return bill_ai.process_pending_bill_scans(ctx.db, connector=ctx.connector, vision=vision, **kw)


def only_submission(ctx):
    return ctx.db.scalars(select(TopupSubmission)).one()


# ---------------------------------------------------------------- Phần 1: thu thập thụ động

def test_unlinked_group_stores_text_photo_document_and_dedupes_retries(ctx, monkeypatch):
    monkeypatch.setattr("app.services.ai.orchestrator.AIOrchestrator.process_chat", lambda *a, **k: pytest.fail("group reached AI"))
    ingest(ctx, photo_update(1, caption="bill đây"))
    ingest(ctx, {**photo_update(1, caption="bill đây"), "update_id": 77001})  # Telegram retry, update_id khác
    ingest(ctx, photo_update(2, kind="document"))
    ingest(ctx, photo_update(3, kind="pdf"))
    ingest(ctx, {"update_id": 5, "message": {"message_id": 4, "date": int(NOW.timestamp()), "text": "tin chữ thường",
                 "chat": {"id": int(UNLINKED), "type": "group", "title": "Nhóm"}, "from": {"id": 555, "first_name": "Khách"}}})
    rows = ctx.db.scalars(select(TelegramMessage).order_by(TelegramMessage.telegram_message_id)).all()
    assert [r.telegram_message_id for r in rows] == [1, 2, 3, 4]
    photo, doc, pdf, plain = rows
    assert (photo.media_type, photo.telegram_file_id, photo.media_mime) == ("photo", "photo-1", "image/jpeg")
    assert (doc.media_type, doc.telegram_file_id, doc.media_mime) == ("document", "doc-2", "image/png")
    assert pdf.media_type == "document" and pdf.bill_scan_status is None  # PDF không phải ảnh -> không quét
    assert photo.bill_scan_status == "QUEUED" and doc.bill_scan_status == "QUEUED" and plain.bill_scan_status is None
    assert photo.customer_id is None and photo.group_title == f"Nhóm {UNLINKED}" and photo.sender_username == "u555"
    assert photo.sender_display_name == "Khách" 
    assert photo.sent_at.replace(tzinfo=timezone.utc) == NOW
    assert ctx.db.scalar(select(TelegramGroup).where(TelegramGroup.group_chat_id == UNLINKED)).title == f"Nhóm {UNLINKED}"
    assert ctx.connector.sent_messages == []  # D-081: không gửi vào nhóm/Admin/ai khác


def test_transfer_text_without_image_is_queued_but_chatter_is_not(ctx):
    for mid, text in enumerate(["đã chuyển khoản 2.000.000 vnd nội dung NAP Allowed", "hôm nay trời đẹp quá", "ok em nhé"], 1):
        ingest(ctx, {"update_id": mid, "message": {"message_id": mid, "date": int(NOW.timestamp()), "text": text,
                     "chat": {"id": int(UNLINKED), "type": "supergroup", "title": "G"}, "from": {"id": 5, "first_name": "A"}}})
    states = [r.bill_scan_status for r in ctx.db.scalars(select(TelegramMessage).order_by(TelegramMessage.telegram_message_id))]
    assert states == ["QUEUED", None, None]


# ---------------------------------------------------------------- Phần 2: worker AI

def test_valid_bill_creates_pending_submission_with_decimal_and_never_moves_money(ctx):
    ctx.connector.mock_files["photo-1"] = JPEG
    ingest(ctx, photo_update(1, caption="NAP Allowed"))
    vision = FakeVision(BILL)
    assert scan(ctx, vision)["done"] == 1
    sub = only_submission(ctx)
    assert (sub.status, sub.source, sub.amount, sub.currency) == ("PENDING", "AI_GROUP", Decimal("1500000"), "VND")
    assert sub.transaction_ref == "FT263480001" and sub.bank_or_wallet == "Vietcombank"
    assert sub.ai_amount == Decimal("1500000") and sub.ai_confidence == Decimal("0.9300")
    assert sub.group_chat_id == UNLINKED and sub.telegram_message_id == 1 and sub.sender_user_id == "555"
    assert sub.customer_id is None  # nhóm chưa gắn: Admin chọn khi duyệt
    assert vision.calls[0][0] == JPEG and vision.calls[0][1] == "image/jpeg"
    assert ctx.db.scalars(select(ClientBalance)).all() == [] and ctx.db.scalars(select(LedgerTransaction)).all() == []
    assert ctx.db.get(TelegramMessage, 1).bill_scan_status == "DONE"
    assert scan(ctx, FakeVision(BILL))["done"] == 0 and len(ctx.db.scalars(select(TopupSubmission)).all()) == 1
    assert ctx.connector.sent_messages == []


def test_linked_group_maps_customer_and_amount_uses_round_half_up(ctx):
    ctx.connector.mock_files["photo-1"] = JPEG
    ingest(ctx, photo_update(1, gid=LINKED, sender=888))
    scan(ctx, FakeVision({**BILL, "amount": "100.1234565", "currency": "USDT"}))
    sub = only_submission(ctx)
    assert sub.customer_id == ctx.customer.id and (sub.amount, sub.currency) == (Decimal("100.123457"), "USDT")


@pytest.mark.parametrize("raw", [{"is_bill": False, "summary": "meme"}, {"is_bill": "true"}, {"amount": "5"}, "not-a-dict", None])
def test_non_bill_images_are_skipped_quietly(ctx, raw):
    ctx.connector.mock_files["photo-1"] = JPEG
    ingest(ctx, photo_update(1))
    assert scan(ctx, FakeVision(raw))["skipped"] == 1
    assert ctx.db.scalars(select(TopupSubmission)).all() == []
    assert ctx.db.get(TelegramMessage, 1).bill_scan_status == "SKIPPED" and ctx.connector.sent_messages == []


@pytest.mark.parametrize("amount,currency,expected", [("1.500.000", "VND", None), ("-5", "VND", None), ("abc", "USD", None),
                                                      ("10", "EUR", None), ("1e3", "VND", None), ("99.5", "USD", Decimal("99.5"))])
def test_unreadable_amount_stays_null_for_admin_to_fill(ctx, amount, currency, expected):
    ctx.connector.mock_files["photo-1"] = JPEG
    ingest(ctx, photo_update(1))
    scan(ctx, FakeVision({**BILL, "amount": amount, "currency": currency}))
    assert only_submission(ctx).amount == expected


def test_duplicate_transaction_ref_is_flagged_and_needs_confirmation(ctx):
    for mid in (1, 2):
        ctx.connector.mock_files[f"photo-{mid}"] = JPEG
        ingest(ctx, photo_update(mid))
    scan(ctx, FakeVision({**BILL, "transaction_ref": "ft-1"}))
    first, second = ctx.db.scalars(select(TopupSubmission).order_by(TopupSubmission.id)).all()
    assert first.duplicate_warning is None and f"#{first.id}" in second.duplicate_warning
    with pytest.raises(bill_ai.BillError) as err:
        bill_ai.approve_submission(ctx.db, second.id, actor="t", customer_id=ctx.customer.id)
    assert err.value.code == "duplicate_warning" and second.status == "PENDING"
    assert ctx.db.scalars(select(LedgerTransaction)).all() == []


def test_ai_failure_keeps_queue_then_marks_error_and_creates_nothing(ctx):
    ctx.connector.mock_files["photo-1"] = JPEG
    ingest(ctx, photo_update(1))
    failing = FakeVision(bill_ai.BillVisionError("HTTP 503"))
    for _ in range(bill_ai.MAX_ATTEMPTS - 1):
        assert scan(ctx, failing)["retry"] == 1
        assert ctx.db.get(TelegramMessage, 1).bill_scan_status == "QUEUED"
    assert scan(ctx, failing)["error"] == 1
    assert ctx.db.get(TelegramMessage, 1).bill_scan_status == "ERROR" and ctx.db.scalars(select(TopupSubmission)).all() == []


def test_missing_file_is_retried_not_guessed_and_no_vision_key_keeps_queue(ctx, monkeypatch):
    ingest(ctx, photo_update(1))  # connector không có byte ảnh
    vision = FakeVision(BILL)
    assert scan(ctx, vision)["retry"] == 1 and vision.calls == []
    ctx.connector.mock_files["photo-1"] = JPEG
    monkeypatch.setattr(bill_ai, "default_vision", lambda db: None)
    assert bill_ai.process_pending_bill_scans(ctx.db, connector=ctx.connector, vision=None) == {"done": 0, "skipped": 0, "retry": 0, "error": 0}
    assert ctx.db.get(TelegramMessage, 1).bill_scan_status == "QUEUED"


def test_leader_bill_is_enriched_not_duplicated(ctx):
    ctx.customer.group_chat_id = LINKED
    ctx.db.commit()
    ctx.connector.mock_files["photo-7"] = JPEG
    sub = TopupSubmission(group_chat_id=LINKED, telegram_message_id=7, customer_id=ctx.customer.id, status="PENDING")
    ctx.db.add(sub)
    ctx.db.commit()
    ingest(ctx, photo_update(7, gid=LINKED, sender=888))
    scan(ctx, FakeVision(BILL))
    row = only_submission(ctx)
    assert row.id == sub.id and row.source == "AI_GROUP" and row.amount == Decimal("1500000")


def test_admin_notification_goes_to_private_admin_chat_only_when_enabled(ctx, monkeypatch):
    ctx.connector.mock_files["photo-1"] = JPEG
    ingest(ctx, photo_update(1))
    monkeypatch.setattr(settings, "telegram_ai_bill_admin_notify", True)
    scan(ctx, FakeVision(BILL))
    assert [m["chat_id"] for m in ctx.connector.sent_messages] == ["900"]


# ---------------------------------------------------------------- Phần 2/3: duyệt & RBAC qua HTTP

def queued_bill(ctx, mid=1, **overrides):
    ctx.connector.mock_files[f"photo-{mid}"] = JPEG
    ingest(ctx, photo_update(mid))
    scan(ctx, FakeVision({**BILL, "transaction_ref": f"REF{mid}", **overrides}))
    return ctx.db.scalars(select(TopupSubmission).order_by(TopupSubmission.id.desc())).first()


def test_admin_approval_posts_deposit_with_edits_audited_and_idempotent(ctx):
    sub = queued_bill(ctx)
    url = f"/api/v1/telegram/topup-submissions/{sub.id}/review"
    listing = ctx.client.get("/api/v1/telegram/topup-submissions?source=AI_GROUP&status=PENDING", headers=ctx.auth(ctx.admin)).json()
    assert listing[0]["amount"] == "1500000.000000" and listing[0]["has_image"] is True and "ai_confidence" in listing[0]
    res = ctx.client.post(url, headers=ctx.auth(ctx.admin), json={"approve": True, "customer_id": ctx.customer.id, "amount": "1450000"})
    assert res.status_code == 200, res.text
    ctx.db.expire_all()
    tx = ctx.db.scalars(select(LedgerTransaction)).one()
    assert (tx.kind, tx.currency, tx.amount, tx.status, tx.customer_id) == ("DEPOSIT", "VND", Decimal("1450000"), "EXECUTED", ctx.customer.id)
    assert ctx.db.scalar(select(ClientBalance.amount).where(ClientBalance.customer_id == ctx.customer.id)) == Decimal("1450000")
    sub = ctx.db.get(TopupSubmission, sub.id)
    assert (sub.status, sub.ai_amount, sub.amount, sub.ledger_transaction_id) == ("APPROVED", Decimal("1500000"), Decimal("1450000"), tx.id)
    actions = [a.action for a in ctx.db.scalars(select(AuditLog).where(AuditLog.entity_type == "topup_submission"))]
    assert "TOPUP_BILL_EDITED" in actions and "TOPUP_BILL_APPROVED" in actions
    assert ctx.client.post(url, headers=ctx.auth(ctx.admin), json={"approve": True, "customer_id": ctx.customer.id}).status_code == 409
    assert ctx.db.scalars(select(LedgerTransaction)).all() == [tx] and ctx.connector.sent_messages == []


def test_approval_requires_customer_and_amount_and_blocks_outside_local(ctx, monkeypatch):
    sub = queued_bill(ctx, amount=None)
    url = f"/api/v1/telegram/topup-submissions/{sub.id}/review"
    r = ctx.client.post(url, headers=ctx.auth(ctx.admin), json={"approve": True})
    assert r.status_code == 422 and "chọn khách" in r.json()["detail"]
    r = ctx.client.post(url, headers=ctx.auth(ctx.admin), json={"approve": True, "customer_id": ctx.customer.id})
    assert r.status_code == 422 and "số tiền" in r.json()["detail"]
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "allow_prepaid_writes", False)
    body = {"approve": True, "customer_id": ctx.customer.id, "amount": "10", "currency": "USD"}
    r = ctx.client.post(url, headers=ctx.auth(ctx.admin), json=body)
    assert r.status_code == 409 and "ADSOS_ALLOW_PREPAID_WRITES" in r.json()["detail"]
    ctx.db.expire_all()
    assert ctx.db.get(TopupSubmission, sub.id).status == "PENDING" and ctx.db.scalars(select(LedgerTransaction)).all() == []


@pytest.mark.parametrize("env", ["production", "staging"])
def test_approval_works_outside_local_when_env_flag_is_on(ctx, monkeypatch, env):
    sub = queued_bill(ctx)
    monkeypatch.setattr(settings, "app_env", env)
    monkeypatch.setattr(settings, "allow_prepaid_writes", True)
    url = f"/api/v1/telegram/topup-submissions/{sub.id}/review"
    r = ctx.client.post(url, headers=ctx.auth(ctx.admin), json={"approve": True, "customer_id": ctx.customer.id})
    assert r.status_code == 200, r.text
    ctx.db.expire_all()
    tx = ctx.db.scalars(select(LedgerTransaction)).one()
    assert (tx.status, tx.amount, tx.currency) == ("EXECUTED", Decimal("1500000"), "VND")
    assert ctx.db.scalar(select(ClientBalance.amount)) == Decimal("1500000")
    assert ctx.db.get(TopupSubmission, sub.id).status == "APPROVED" and ctx.connector.sent_messages == []
    # Staff vẫn bị chặn ở tầng quyền dù cờ đã bật.
    other = queued_bill(ctx, mid=2)
    denied = ctx.client.post(f"/api/v1/telegram/topup-submissions/{other.id}/review", headers=ctx.auth(ctx.staff), json={"approve": True, "customer_id": ctx.customer.id})
    assert denied.status_code == 403 and len(ctx.db.scalars(select(LedgerTransaction)).all()) == 1


def test_reject_never_touches_ledger_or_group(ctx):
    sub = queued_bill(ctx)
    r = ctx.client.post(f"/api/v1/telegram/topup-submissions/{sub.id}/review", headers=ctx.auth(ctx.admin), json={"approve": False})
    assert r.status_code == 200 and ctx.db.get(TopupSubmission, sub.id).status == "REJECTED"
    assert ctx.db.scalars(select(LedgerTransaction)).all() == [] and ctx.connector.sent_messages == []


def test_telegram_callback_cannot_approve_ai_bill(ctx):
    sub = queued_bill(ctx)
    res = TelegramBotAgent.review_topup_submission(ctx.db, sub.id, approve=True, actor="tg", notifier=ctx.connector)
    assert res["ok"] is False and ctx.db.get(TopupSubmission, sub.id).status == "PENDING"


def test_staff_gets_403_on_list_review_and_image_proxy(ctx):
    sub = queued_bill(ctx)
    for method, url, body in [("get", "/api/v1/telegram/topup-submissions", None),
                              ("post", f"/api/v1/telegram/topup-submissions/{sub.id}/review", {"approve": True, "customer_id": ctx.customer.id}),
                              ("get", f"/api/v1/telegram/topup-submissions/{sub.id}/image", None)]:
        res = getattr(ctx.client, method)(url, headers=ctx.auth(ctx.staff), **({"json": body} if body else {}))
        assert res.status_code == 403, url
    assert ctx.db.get(TopupSubmission, sub.id).status == "PENDING" and ctx.db.scalars(select(LedgerTransaction)).all() == []


def test_image_proxy_streams_validated_image_without_token_exposure(ctx):
    sub = queued_bill(ctx)
    res = ctx.client.get(f"/api/v1/telegram/topup-submissions/{sub.id}/image", headers=ctx.auth(ctx.admin))
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg" and res.content == JPEG
    assert res.headers["cache-control"] == "private, no-store" and res.headers["x-content-type-options"] == "nosniff"
    ctx.connector.mock_files["photo-1"] = b"<html>not an image</html>"
    assert ctx.client.get(f"/api/v1/telegram/topup-submissions/{sub.id}/image", headers=ctx.auth(ctx.admin)).status_code == 415


# ---------------------------------------------------------------- Phần 3: Copilot đọc hội thoại

def test_copilot_reads_two_way_history_of_unlinked_group_by_time_for_admin_only(ctx):
    base = {"chat": {"id": int(UNLINKED), "type": "supergroup", "title": "Nhóm lạ"}}
    stamps = {1: ("555", "Khách", NOW), 2: ("900", "Admin", NOW.replace(hour=4)), 3: ("777", "Nhân viên", NOW.replace(day=15))}
    for mid, (sender, name, moment) in stamps.items():
        ingest(ctx, {"update_id": mid, "message": {**base, "message_id": mid, "date": int(moment.timestamp()),
                     "from": {"id": int(sender), "first_name": name}, "text": f"tin {mid} chuyển khoản"}})
    ingest(ctx, photo_update(4))
    admin_ctx = ToolContext(role="staff", staff_user_id=ctx.admin.id)
    day = read_group_history(ctx.db, admin_ctx, group_chat_id=UNLINKED, from_date="2026-12-14", to_date="2026-12-14")
    assert day["status"] == "success" and [m["telegram_message_id"] for m in day["messages"]] == [1, 4, 2]  # theo giờ gốc Telegram
    assert {m["sender_role"] for m in day["messages"]} >= {"ADMIN", "UNKNOWN"} and day["messages"][1]["media_type"] == "photo"
    by_name = read_group_history(ctx.db, admin_ctx, group_name="lạ", keyword="chuyển khoản")
    assert [m["telegram_message_id"] for m in by_name["messages"]] == [1, 2, 3]
    staff_ctx = ToolContext(role="staff", staff_user_id=ctx.staff.id)
    for kwargs in ({"group_chat_id": UNLINKED}, {"group_name": "lạ"}, {"customer_id": ctx.other.id}):
        denied = read_group_history(ctx.db, staff_ctx, **kwargs)
        assert denied["status"] in ("forbidden", "not_found") and not denied.get("messages")
