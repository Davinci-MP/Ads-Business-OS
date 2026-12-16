"""Telegram cho khách hàng: cách ly dữ liệu, cổng xác thực endpoint, webhook tự tạo secret, polling không cướp bot."""

from app.models.telegram import TelegramMessage
import asyncio
import itertools
from threading import Event

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.connectors.meta import MetaAPIError, MetaAdsConnector
from app.connectors.telegram import TelegramAPIError, TelegramBotConnector, TelegramDeliveryPaused
from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.db import get_db
from app.jobs.meta_sync_job import flush_outbox
from app.jobs.telegram_polling import remote_webhook_blocks_polling
from app.main import app
from app.models.app_setting import AppSetting
from app.models.customer import Customer
from app.models.finance import OUTBOX_PENDING, TelegramOutbox
from app.models.staff import StaffUser
from app.models.telegram import TelegramActivityLog, TelegramBotConfig
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.ai.tools.base import ToolContext
from app.services.ai.tools.customer_tools import customer_get_my_ad_accounts
from app.services.app_settings import TELEGRAM_DELIVERY_PAUSE_KEY, save_telegram_delivery_pause
from app.services.telegram_bot import TelegramBotAgent
from app.services.via_manager import encrypt_via_credentials

_seq = itertools.count(1)
STAFF_CHAT = "1000"
WEBHOOK = "https://api.vextech.vn/api/v1/telegram/webhook"


@pytest.fixture(autouse=True)
def _env(monkeypatch, engine):
    monkeypatch.setattr(settings, "exchange_master_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "telegram_webhook_secret", "")
    yield
    with Session(engine) as cleanup:  # DB test dùng chung cả phiên
        for row in cleanup.scalars(select(TelegramBotConfig)).all():
            cleanup.delete(row)
        cleanup.commit()


@pytest.fixture()
def clear_delivery_setting(db):
    yield
    db.rollback()
    with Session(db.get_bind()) as cleanup:
        row = cleanup.get(AppSetting, TELEGRAM_DELIVERY_PAUSE_KEY)
        if row is not None:
            cleanup.delete(row)
            cleanup.commit()


class SpyMeta(MetaAdsConnector):
    def __init__(self):
        super().__init__(use_mock=True)
        self.insight_calls: list[str] = []

    def get_performance_insights(self, act_id, *args, **kwargs):
        self.insight_calls.append(act_id)
        return super().get_performance_insights(act_id, *args, **kwargs)


def _agent():
    tg = TelegramBotConnector(bot_token="x", admin_chat_id=STAFF_CHAT, allowed_chat_ids=[STAFF_CHAT], use_mock=True)
    meta = SpyMeta()
    return TelegramBotAgent(meta_connector=meta, telegram_connector=tg), tg, meta


def _via(db) -> ViaProfile:
    n = next(_seq)
    via = ViaProfile(uid=f"88000000{n:04d}", profile_name=f"tg via {n}", profile_dir=f"profiles/tg{n}", user_agent="UA",
                     encrypted_credentials=encrypt_via_credentials({"access_token": "EAAQtgtoken"}), token_status="ACTIVE")
    db.add(via)
    db.commit()
    return via


def _customer(db, name, chat_id=None, username=None) -> Customer:
    if chat_id and username is None:
        username = f"khach_{chat_id}"
    customer = Customer(name=name, telegram_chat_id=chat_id, telegram_username=username, is_active=True)
    db.add(customer)
    db.commit()
    return customer


def _account(db, via, customer, name, **kw) -> SyncedAdAccount:
    n = next(_seq)
    acc = SyncedAdAccount(via_profile_id=via.id, customer_id=customer.id, act_id=f"7700{n:06d}", name=name,
                          account_status=kw.pop("account_status", 1), currency=kw.pop("currency", "USD"),
                          amount_spent=kw.pop("amount_spent", 123.45), balance=kw.pop("balance", 10.0))
    db.add(acc)
    db.commit()
    return acc


def _update(chat_id, text, username=None, *, chat_type="private", sender_id=None):
    return {"update_id": next(_seq) + 5_000_000,
            "message": {"chat": {"id": int(chat_id), "type": chat_type}, "text": text,
                        "from": {"id": int(sender_id or chat_id), "username": username or f"khach_{chat_id}", "first_name": "Khach"}}}


def _chat_id() -> str:
    return str(6_000_000 + next(_seq))


def _last_text(tg) -> str:
    return tg.sent_messages[-1]["text"]


# --------------------------------------------------------------------- cách ly khách / nhân viên
def test_chat_la_bi_tu_choi_voi_thong_bao_trung_tinh(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    # D-104: tin tự do của khách chưa liên kết chỉ được lưu cho /inbox, bot im lặng
    res = agent.process_update(db, _update(chat, "xin chào"))
    assert res["status"] == "recorded" and res["tier"] == "inbox_silent"
    assert [m for m in tg.sent_messages if m["chat_id"] == chat] == []
    # lệnh "/" có sẵn vẫn trả lời bình thường, không lộ tên biến môi trường nội bộ
    agent.process_update(db, _update(chat, "/myid"))
    text = _last_text(tg)
    assert chat in text and "Chat ID" in text
    assert "ADSOS_" not in text


def test_khach_chi_thay_tai_khoan_cua_minh(db):
    agent, tg, _ = _agent()
    via = _via(db)
    chat_a, chat_b = _chat_id(), _chat_id()
    cust_a = _customer(db, "Khach A", chat_a, "Khach_Dung_Chu")
    cust_b = _customer(db, "Khach B", chat_b)
    tg.allowed_chat_ids.add(chat_a)
    acc_a = _account(db, via, cust_a, "Tai khoan cua A")
    acc_b = _account(db, via, cust_b, "Tai khoan bi mat cua B", amount_spent=999.0)

    res = agent.process_update(db, _update(chat_a, "/tk", username="khach_dung_chu"))
    assert res["status"] == "processed"
    reply = _last_text(tg)
    assert "Tai khoan cua A" in reply and acc_a.act_id in reply
    assert "bi mat cua B" not in reply and acc_b.act_id not in reply
    assert "act_mock" not in reply  # không bao giờ trả dữ liệu giả cho khách


def test_khach_khong_xem_duoc_bao_cao_tai_khoan_khac(db):
    agent, tg, meta = _agent()
    via = _via(db)
    chat_a, chat_b = _chat_id(), _chat_id()
    cust_a = _customer(db, "Khach A2", chat_a)
    cust_b = _customer(db, "Khach B2", chat_b)
    _account(db, via, cust_a, "TK A2")
    acc_b = _account(db, via, cust_b, "TK B2")

    agent.process_update(db, _update(chat_a, f"/baocao {acc_b.act_id} today"))
    reply = _last_text(tg)
    assert "không thuộc quyền của bạn" in reply
    assert acc_b.act_id not in reply  # không xác nhận tài khoản có tồn tại
    assert meta.insight_calls == []  # không gọi Meta cho tài khoản của người khác


def test_staff_tk_reads_saved_accounts_without_live_meta_calls(db, monkeypatch):
    _, tg, _ = _agent()
    meta = MetaAdsConnector(use_mock=False)
    agent = TelegramBotAgent(meta_connector=meta, telegram_connector=tg)
    customer = _customer(db, "Khach da dong bo", _chat_id())
    saved = _account(db, _via(db), customer, "!000 TK da dong bo USD", amount_spent=123.45)

    def unexpected_call(*args):
        pytest.fail("/tk phải ưu tiên dữ liệu TKQC đã đồng bộ")

    monkeypatch.setattr(meta, "get_ad_accounts", unexpected_call)
    monkeypatch.setattr(meta, "get_ad_account_billing_health", unexpected_call)
    assert agent.process_update(db, _update(STAFF_CHAT, "/tk"))["status"] == "processed"
    assert saved.act_id in _last_text(tg) and "123.45 USD" in _last_text(tg)
    assert "dữ liệu đồng bộ đã lưu" in _last_text(tg)


def test_tk_long_list_sends_only_requested_page_and_deduplicates_in_flight(db, monkeypatch):
    agent, tg, _ = _agent()
    via = _via(db)
    chat = _chat_id()
    customer = _customer(db, "Khach phan trang", chat)
    other = _customer(db, "Khach ngoai phan trang", _chat_id())
    accounts = [_account(db, via, customer, f"TK {i:02d} " + "&" * 200) for i in range(25)]
    hidden = _account(db, via, other, "TK ngoai phan trang")
    update = _update(chat, "/tk")
    original_send = tg.send_message

    def send_with_retry(chat_id, text):
        with Session(db.get_bind()) as retry_db:
            assert agent.process_update(retry_db, update)["status"] == "duplicate"
        return original_send(chat_id, text)

    monkeypatch.setattr(tg, "send_message", send_with_retry)
    assert agent.process_update(db, update)["status"] == "processed"
    assert len(tg.sent_messages) == 1
    assert len(_last_text(tg)) <= 3800
    assert "Trang 1/5" in _last_text(tg) and "/tk 2" in _last_text(tg)
    assert accounts[0].act_id in _last_text(tg)
    assert f"act_{accounts[0].act_id}" not in _last_text(tg)
    assert accounts[6].act_id not in _last_text(tg)

    assert agent.process_update(db, _update(chat, "/tk 2"))["status"] == "processed"
    assert len(tg.sent_messages) == 2 and "Trang 2/5" in _last_text(tg)
    assert accounts[6].act_id in _last_text(tg)
    assert f"act_{accounts[6].act_id}" not in _last_text(tg)
    assert f"act_{accounts[0].act_id}" not in _last_text(tg)
    assert f"act_{hidden.act_id}" not in _last_text(tg)


def test_tk_send_failure_does_not_resend_same_update(db, monkeypatch):
    agent, tg, _ = _agent()
    chat = _chat_id()
    _customer(db, "Khach loi mang Telegram", chat)
    update = _update(chat, "/tk")
    original_send = tg.send_message

    def send_then_lose_response(chat_id, text):
        original_send(chat_id, text)
        raise TelegramAPIError("Mất phản hồi mô phỏng")

    monkeypatch.setattr(tg, "send_message", send_then_lose_response)
    assert agent.process_update(db, update)["status"] == "delivery_failed"
    assert agent.process_update(db, update)["status"] == "duplicate"
    log = db.scalar(select(TelegramActivityLog).where(TelegramActivityLog.update_id == str(update["update_id"])))
    assert len(tg.sent_messages) == 1 and log.status == "ERROR"


def test_today_report_returns_partial_results_and_keeps_currencies_separate(db, monkeypatch):
    agent, tg, meta = _agent()
    via = _via(db)
    chat = _chat_id()
    customer = _customer(db, "Khach bao cao theo ky", chat)
    other = _customer(db, "Khach bao cao khac", _chat_id())
    failed = _account(db, via, customer, "TK API loi")
    usd = _account(db, via, customer, "TK USD")
    vnd = _account(db, via, customer, "TK VND", currency="VND")
    blocked = _account(db, via, customer, "TK bi han che")
    hidden = _account(db, via, other, "TK khach khac")

    def billing(act_id):
        return {"account_status": 2 if act_id == f"act_{blocked.act_id}" else 1, "balance": "0"}

    def insights(act_id, date_preset):
        assert date_preset == "today"
        meta.insight_calls.append(act_id)
        if act_id == f"act_{failed.act_id}":
            raise MetaAPIError("Lỗi Meta mô phỏng", status_code=400)
        if act_id == f"act_{usd.act_id}":
            return [{"campaign_name": "Camp <USD>", "account_currency": "USD", "spend": "12.50"}]
        return [{"campaign_name": "Camp VND", "account_currency": "VND", "spend": "1000"}]

    monkeypatch.setattr(meta, "get_ad_account_billing_health", billing)
    monkeypatch.setattr(meta, "get_performance_insights", insights)
    assert agent.process_update(db, _update(chat, "/baocao@bot to day"))["status"] == "processed"
    reply = _last_text(tg)
    assert "HÔM NAY" in reply and "Camp &lt;USD&gt;" in reply
    assert "12.50 USD · 1,000 VND" in reply
    assert "2/4 TKQC chưa đọc được báo cáo" in reply
    assert f"act_{hidden.act_id}" not in reply
    assert set(meta.insight_calls) == {f"act_{row.act_id}" for row in (failed, usd, vnd)}


def test_khach_bi_chan_cac_lenh_chi_danh_cho_nhan_vien(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    _customer(db, "Khach C", chat)
    for command in ("/status", "/khoatk 123", "/set_bm 1 BM_01", "/lencamp x", "/batcamp x", "/tatcamp x"):
        res = agent.process_update(db, _update(chat, command))
        assert res["status"] == "rejected" and res["reason"] in {"staff_only", "admin_only"}, command
        assert "chỉ dành" in _last_text(tg), command


def test_khach_gap_tro_giup_rieng_khong_lo_lenh_noi_bo(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    _customer(db, "Khach <D>", chat)
    agent.process_update(db, _update(chat, "/help"))
    reply = _last_text(tg)
    assert "/tk" in reply and "/baocao" in reply
    assert "/khoatk" not in reply and "/set_bm" not in reply
    assert "&lt;D&gt;" in reply  # tên khách được escape HTML, không làm hỏng định dạng tin nhắn


def test_username_dung_khong_tu_gan_chat_id(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    customer = _customer(db, "Khach U", username="khach_username_u")
    res = agent.process_update(db, _update(chat, "/tk", username="Khach_Username_U"))
    assert res["status"] == "rejected"
    db.refresh(customer)
    assert customer.telegram_chat_id is None


def test_tk_tu_choi_danh_tinh_thieu_sai_hoac_chat_nhom(db):
    agent, tg, _ = _agent()
    chat_a, chat_b = _chat_id(), _chat_id()
    customer = _customer(db, "Khach Xac Minh", chat_a, "khach_xac_minh")
    _customer(db, "Khach Khac", chat_b, "khach_khac")
    account = _account(db, _via(db), customer, "TK da gan")

    for update in (
        _update(chat_a, "/tk", username="khach_khac"),  # username của khách khác -> chống nhầm
        _update(chat_b, "/tk", username="khach_xac_minh"),  # username của khách khác -> chống nhầm
        _update(chat_a, "/tk", username="khach_xac_minh", chat_type="supergroup"),  # chat nhóm
        _update(chat_a, "/tk", username="khach_xac_minh", sender_id=chat_b),  # người gửi != chat riêng
    ):
        assert agent.process_update(db, update)["status"] == "rejected"
        assert account.act_id not in _last_text(tg)
    db.refresh(customer)
    assert (customer.telegram_chat_id, customer.telegram_username) == (chat_a, "khach_xac_minh")


def test_tk_chap_nhan_chi_bang_chat_id_khi_khong_co_username(db):
    """Khách không đặt @username Telegram: vẫn nhận diện bằng chat_id và trả đúng TK đã gán (D-080)."""
    agent, tg, _ = _agent()
    chat = _chat_id()
    customer = _customer(db, "Khach Khong Username", chat, "khach_khong_username")
    account = _account(db, _via(db), customer, "TK cua khach khong username")

    # Tin nhắn không kèm trường username (tài khoản Telegram không đặt @username)
    update = _update(chat, "/tk")
    del update["message"]["from"]["username"]
    res = agent.process_update(db, update)
    assert res["status"] == "processed"
    assert account.act_id.removeprefix("act_") in _last_text(tg)


def test_tk_chat_id_dung_username_la_khong_thuoc_ai_van_nhan(db):
    """chat_id đúng nhưng username trong tin không khớp hồ sơ và không thuộc khách nào -> vẫn nhận theo chat_id."""
    agent, tg, _ = _agent()
    chat = _chat_id()
    customer = _customer(db, "Khach Co Username Cu", chat, "username_da_dang_ky")
    account = _account(db, _via(db), customer, "TK theo chat id")
    res = agent.process_update(db, _update(chat, "/tk", username="username_moi_chua_ai_dung"))
    assert res["status"] == "processed"
    assert account.act_id.removeprefix("act_") in _last_text(tg)


def test_tk_tu_choi_chat_id_trung_va_ho_so_vo_hieu_hoa(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    customer = _customer(db, "Khach Trung ID", chat, "khach_trung_id")
    other = _customer(db, "Khach Trung ID Khac", chat, "khach_trung_id_khac")
    account = _account(db, _via(db), customer, "TK can bao ve")
    assert agent.process_update(db, _update(chat, "/tk", username="khach_trung_id"))["status"] == "rejected"
    customer.is_active = other.is_active = False
    db.commit()
    assert agent.process_update(db, _update(chat, "/tk", username="khach_trung_id"))["status"] == "rejected"
    assert account.act_id not in _last_text(tg)


def test_nhan_vien_trong_whitelist_van_dung_day_du_lenh(db):
    agent, tg, _ = _agent()
    agent.process_update(db, _update(STAFF_CHAT, "/tk"))
    assert "DANH SÁCH TÀI KHOẢN QUẢNG CÁO" in _last_text(tg)
    agent.process_update(db, _update(STAFF_CHAT, "/status"))
    assert "TRẠNG THÁI HỆ THỐNG" in _last_text(tg)


def test_khach_chat_tu_do_khong_goi_ai_chi_luu_va_day_inbox(db, monkeypatch):
    """D-103: tin tự do của khách không bao giờ qua AI Copilot; chỉ lưu DB để nhân viên trả lời ở /inbox."""
    from app.services.ai.orchestrator import AIOrchestrator

    calls = []
    monkeypatch.setattr(AIOrchestrator, "process_chat", lambda self, **kw: calls.append(kw) or {"reply": "AI không được gọi"})
    agent, tg, _ = _agent()
    chat = _chat_id()
    cust_e = _customer(db, "Khach E", chat)
    cust_e.allow_bot_inbox = True
    db.commit()
    before = len(tg.sent_messages)
    res = agent.process_update(db, _update(chat, "xin chao ban"))
    assert res["status"] == "recorded" and calls == []
    assert [m["chat_id"] for m in tg.sent_messages[before:]] != [chat]  # không có tin trả lời cho khách
    row = db.scalar(select(TelegramMessage).where(TelegramMessage.chat_id == chat))
    assert row.direction == "INBOUND" and row.text == "xin chao ban" and row.customer_id == cust_e.id


def test_loi_noi_bo_khong_ro_ri_cho_khach(db, monkeypatch):
    agent, tg, _ = _agent()
    chat = _chat_id()
    _customer(db, "Khach F", chat)
    monkeypatch.setattr(TelegramBotAgent, "_customer_accounts_text",
                        lambda self, session, customer, page: (_ for _ in ()).throw(RuntimeError("duong-dan-noi-bo C:/secret")))
    agent.process_update(db, _update(chat, "/tk"))
    reply = _last_text(tg)
    assert "duong-dan-noi-bo" not in reply and "secret" not in reply


def test_cong_cu_ai_cua_khach_thay_tai_khoan_gan_qua_ads_check(db):
    via = _via(db)
    cust = _customer(db, "Khach G", _chat_id())
    other = _customer(db, "Khach H", _chat_id())
    mine = _account(db, via, cust, "TK gan qua ADS CHECK", account_status=3, balance=55.5)
    _account(db, via, other, "TK cua nguoi khac")
    ctx = ToolContext(role="customer", customer_id=cust.id, customer_name=cust.name, telegram_chat_id=cust.telegram_chat_id)
    result = customer_get_my_ad_accounts(db, ctx)
    names = [a["name"] for a in result["accounts"]]
    assert names == ["TK gan qua ADS CHECK"]
    item = result["accounts"][0]
    assert item["meta_ad_account_id"] == f"act_{mine.act_id}" and item["status"] == "UNSETTLED"
    assert item["outstanding_balance"] == 55.5 and item["currency"] == "USD"


# --------------------------------------------------------------------- cổng xác thực endpoint
@pytest.fixture()
def remote(db):
    """Client giả lập người gọi từ Internet (không phải máy local)."""
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app, base_url="https://api.vextech.vn", client=("203.0.113.9", 50000))
    finally:
        app.dependency_overrides.clear()


def _owner_headers(db) -> dict:
    n = next(_seq)
    owner = StaffUser(username=f"tg_owner_{n}", full_name="Owner", password_hash=hash_password("Secret123!"),
                      role="OWNER", is_active=True)
    db.add(owner)
    db.commit()
    return {"Authorization": f"Bearer {create_access_token(owner.id)}"}


@pytest.mark.parametrize(("method", "path"), [
    ("get", "/api/v1/telegram/status"),
    ("get", "/api/v1/telegram/activity-logs"),
    ("get", "/api/v1/telegram/rules"),
    ("get", "/api/v1/telegram/config"),
])
def test_endpoint_telegram_doc_bi_chan_voi_nguoi_la(remote, db, method, path):
    assert getattr(remote, method)(path).status_code == 401
    assert getattr(remote, method)(path, headers=_owner_headers(db)).status_code == 200


def test_dispatch_khong_con_tin_chat_id_tu_khai(remote, db):
    # Trước đây chỉ cần biết một chat_id nằm trong whitelist là chạy được lệnh quản trị.
    res = remote.post("/api/v1/telegram/dispatch", json={"command": "/khoatk act_1", "chat_id": STAFF_CHAT, "actor": "ke_xau"})
    assert res.status_code == 401
    ok = remote.post("/api/v1/telegram/dispatch", json={"command": "/help", "actor": "owner"}, headers=_owner_headers(db))
    assert ok.status_code == 200


def test_webhook_van_chi_nhan_khi_dung_secret(remote):
    assert remote.post("/api/v1/telegram/webhook", json={}).status_code == 403


def test_delivery_pause_requires_admin_and_webhook_does_not_replay(remote, db, monkeypatch, clear_delivery_setting):
    _, tg, _ = _agent()
    monkeypatch.setattr(settings, "telegram_webhook_secret", "webhook-thu-nghiem")
    monkeypatch.setattr("app.api.v1.telegram_bot.get_configured_telegram_connector", lambda _: tg)
    headers = _owner_headers(db)
    delivery = "/api/v1/telegram/delivery"
    webhook = "/api/v1/telegram/webhook"
    hook_headers = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_webhook_secret}
    chat = _chat_id()
    _customer(db, "Khach tam ngung", chat)
    update = _update(chat, "/tk")

    assert remote.get(delivery).status_code == 401
    assert remote.put(delivery, json={"paused": True}).status_code == 401
    assert remote.get(delivery, headers=headers).json() == {"paused": False}
    assert remote.put(delivery, headers=headers, json={"paused": True}).json() == {"paused": True}
    assert remote.get(delivery, headers=headers).json() == {"paused": True}
    assert remote.post(webhook, json=update).status_code == 403
    paused_update = remote.post(webhook, headers=hook_headers, json=update)
    assert paused_update.status_code == 200 and paused_update.json()["result"]["status"] == "paused"
    assert remote.post("/api/v1/telegram/test-send", headers=headers, json={"message": "Tin thử"}).status_code == 409
    assert tg.sent_messages == []

    assert remote.put(delivery, headers=headers, json={"paused": False}).json() == {"paused": False}
    assert remote.post(webhook, headers=hook_headers, json=update).json()["result"]["status"] == "duplicate"
    assert remote.post(webhook, headers=hook_headers, json=_update(chat, "/tk")).json()["result"]["status"] == "processed"
    assert len(tg.sent_messages) == 1


def test_delivery_pause_blocks_live_sender_and_preserves_outbox(monkeypatch):
    engine = create_engine("sqlite://")
    AppSetting.__table__.create(engine)
    TelegramOutbox.__table__.create(engine)
    monkeypatch.setattr("app.db.SessionLocal", lambda: Session(engine))
    sent = []

    def mocked_send(url, *, json, timeout):
        sent.append(json["text"])
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr("app.connectors.telegram.httpx.post", mocked_send)
    connector = TelegramBotConnector(bot_token="fixture", admin_chat_id=STAFF_CHAT)
    with Session(engine) as db:
        db.add_all(TelegramOutbox(message=f"Thông báo {i}") for i in range(7))
        save_telegram_delivery_pause(db, True)
        db.commit()

        with pytest.raises(TelegramDeliveryPaused):
            connector.send_message(STAFF_CHAT, "Phản hồi")
        with pytest.raises(TelegramDeliveryPaused):
            connector.send_admin_message("Cảnh báo")
        assert flush_outbox(db, connector) == 0 and sent == []
        assert all(row.status == OUTBOX_PENDING and row.attempts == 0 for row in db.scalars(select(TelegramOutbox)))

        save_telegram_delivery_pause(db, False)
        db.commit()
        assert flush_outbox(db, connector) == 5 and len(sent) == 5
        db.commit()
        assert flush_outbox(db, connector) == 2 and len(sent) == 7
    engine.dispose()


def test_delivery_pause_interrupts_report_between_messages(db, monkeypatch, clear_delivery_setting):
    headers = _owner_headers(db)
    chat = _chat_id()
    _customer(db, "Khach bao cao dang gui", chat)
    update = _update(chat, "/baocao today")
    engine = db.get_bind()
    entered_send, release_send = Event(), Event()
    sent = []
    telegram = TelegramBotConnector(bot_token="fixture", admin_chat_id=STAFF_CHAT)
    monkeypatch.setattr(settings, "telegram_webhook_secret", "webhook-thu-nghiem")
    monkeypatch.setattr("app.db.SessionLocal", lambda: Session(engine))
    monkeypatch.setattr("app.api.v1.telegram_bot.get_configured_telegram_connector", lambda _: telegram)
    monkeypatch.setattr(TelegramBotAgent, "dispatch_command", lambda *args, **kwargs: "\n".join(["x" * 150] * 60))

    def blocked_send(url, *, json, timeout):
        sent.append(json["text"])
        entered_send.set()
        assert release_send.wait(5)
        return httpx.Response(200, json={"ok": True})

    def request_db():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr("app.connectors.telegram.httpx.post", blocked_send)
    app.dependency_overrides[get_db] = request_db

    async def simulate():
        transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="https://api.vextech.vn") as client:
            hook_headers = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_webhook_secret}
            sending = asyncio.create_task(client.post("/api/v1/telegram/webhook", headers=hook_headers, json=update))
            try:
                assert await asyncio.to_thread(entered_send.wait, 3)
                stop = await client.put("/api/v1/telegram/delivery", headers=headers, json={"paused": True})
                assert stop.status_code == 200 and stop.json()["paused"] is True
            finally:
                release_send.set()
                result = await sending
            assert result.json()["result"]["status"] == "paused" and len(sent) == 1
            assert (await client.put("/api/v1/telegram/delivery", headers=headers, json={"paused": False})).status_code == 200
            retry = await client.post("/api/v1/telegram/webhook", headers=hook_headers, json=update)
            assert retry.json()["result"]["status"] == "duplicate" and len(sent) == 1

    try:
        asyncio.run(simulate())
    finally:
        app.dependency_overrides.pop(get_db, None)


# --------------------------------------------------------------------- webhook tự tạo secret
def test_luu_webhook_tu_tao_secret_va_khong_doi_lai(remote, db, monkeypatch):
    seen: list = []
    monkeypatch.setattr(TelegramBotConnector, "set_webhook",
                        lambda self, url, secret_token=None: seen.append((url, secret_token)) or {"ok": True})
    headers = _owner_headers(db)

    first = remote.post("/api/v1/telegram/config", json={"webhook_url": WEBHOOK}, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["webhook_secret_generated"] is True and first.json()["webhook_set"] is True
    url, secret = seen[0]
    assert url == WEBHOOK and secret and len(secret) >= 32

    cfg = db.scalar(select(TelegramBotConfig))
    assert cfg.encrypted_webhook_secret and secret not in cfg.encrypted_webhook_secret  # lưu mã hóa

    second = remote.post("/api/v1/telegram/config", json={"webhook_url": WEBHOOK}, headers=headers)
    assert second.json()["webhook_secret_generated"] is False
    assert seen[1][1] == secret  # dùng lại secret cũ, không xoay vòng làm hỏng webhook đang chạy


@pytest.mark.parametrize("bad_url", [
    "http://api.vextech.vn/api/v1/telegram/webhook",
    "https://localhost/api/v1/telegram/webhook",
    "https://api.vextech.vn/sai-duong-dan",
    "https://api.vextech.vn/api/v1/telegram/webhook?x=1",
])
def test_webhook_url_sai_bi_tu_choi_va_khong_luu(remote, db, bad_url):
    res = remote.post("/api/v1/telegram/config", json={"webhook_url": bad_url}, headers=_owner_headers(db))
    assert res.status_code == 422
    assert db.scalar(select(TelegramBotConfig)) is None


def test_goi_y_webhook_url_theo_ten_mien_may_chu(remote, db):
    res = remote.get("/api/v1/telegram/config", headers=_owner_headers(db))
    assert res.json()["suggested_webhook_url"] == WEBHOOK


# --------------------------------------------------------------------- polling không cướp bot của server
class _FakeConnector:
    def __init__(self, url=None, error=False):
        self._url, self._error = url, error

    def get_webhook_info(self):
        if self._error:
            raise RuntimeError("offline")
        return {"result": {"url": self._url or ""}}


@pytest.mark.parametrize(("url", "error", "explicit", "blocks"), [
    ("https://api.vextech.vn/api/v1/telegram/webhook", False, None, True),   # server đang giữ webhook
    ("https://api.vextech.vn/api/v1/telegram/webhook", False, True, False),  # chủ động ép polling
    ("http://localhost:8000/api/v1/telegram/webhook", False, None, False),   # webhook của chính máy này
    ("", False, None, False),                                                # chưa có webhook
    (None, True, None, False),                                               # không hỏi được Telegram
])
def test_polling_khong_xoa_webhook_cua_may_chu_khac(monkeypatch, url, error, explicit, blocks):
    monkeypatch.setattr(settings, "telegram_polling_enabled", explicit)
    assert remote_webhook_blocks_polling(_FakeConnector(url, error)) is blocks


# --------------------------------------------------------------------- /myid công khai & nút bấm nhanh
def test_myid_khach_moi_co_username_va_khong_lo_du_lieu_noi_bo(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    _customer(db, "Khach Bi Mat", _chat_id(), "secret_cust")

    res = agent.process_update(db, _update(chat, "/myid@AdsOSBot", username="khach_moi"))
    assert res["status"] == "processed"
    msg = tg.sent_messages[-1]
    assert msg["parse_mode"] == "HTML"
    assert f"<code>{chat}</code>" in msg["text"]
    assert "<code>@khach_moi</code>" in msg["text"]
    assert "User ID của bạn" not in msg["text"]
    assert "Khach Bi Mat" not in msg["text"]
    assert "secret_cust" not in msg["text"]


def test_myid_khach_chua_dat_username(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    update = {
        "update_id": next(_seq) + 5_000_000,
        "message": {
            "chat": {"id": int(chat), "type": "private"},
            "text": "/myid",
            "from": {"id": int(chat), "first_name": "Khach"},
        },
    }
    res = agent.process_update(db, update)
    assert res["status"] == "processed"
    text = _last_text(tg)
    assert f"<code>{chat}</code>" in text
    assert "Chưa có (bạn cần đặt Username trong Cài đặt Telegram)" in text


def test_myid_trong_group_hien_them_user_id(db):
    agent, tg, _ = _agent()
    group_chat = -100999888777
    user_id = 7123456
    res = agent.process_update(
        db,
        _update(group_chat, "/myid", username="member_nhom", chat_type="supergroup", sender_id=user_id),
    )
    # Theo quy tắc mới: /myid bị bỏ qua hoàn toàn trong group/supergroup
    assert res is None
    assert len(tg.sent_messages) == 0

    # Trong chat riêng (private), /myid vẫn trả về đầy đủ Chat ID và Username
    priv_res = agent.process_update(
        db,
        _update(user_id, "/myid", username="member_nhom", chat_type="private", sender_id=user_id),
    )
    assert priv_res["status"] == "processed"
    text = _last_text(tg)
    assert f"<code>{user_id}</code>" in text
    assert "<code>@member_nhom</code>" in text


def test_start_chua_xac_thuc_hien_nut_myid_va_bam_callback_tra_id(db):
    agent, tg, _ = _agent()
    chat = _chat_id()
    res = agent.process_update(db, _update(chat, "/start", username="new_user"))
    assert res["status"] == "processed"
    start_msg = tg.sent_messages[-1]
    buttons = start_msg["reply_markup"]["inline_keyboard"][0]
    assert buttons[0]["callback_data"] == "/myid"

    cb_update = {
        "update_id": next(_seq) + 5_000_000,
        "callback_query": {
            "id": "cb_123",
            "from": {"id": int(chat), "username": "new_user", "first_name": "New"},
            "message": {"chat": {"id": int(chat), "type": "private"}},
            "data": "/myid",
        },
    }
    cb_res = agent.process_update(db, cb_update)
    assert cb_res["status"] == "processed"
    assert f"<code>{chat}</code>" in _last_text(tg)
    assert "<code>@new_user</code>" in _last_text(tg)


def test_sync_private_commands_bao_gom_myid(remote, db, monkeypatch):
    captured: list[list[dict[str, str]]] = []
    deleted_scopes: list[dict | None] = []
    chat_cmds: list[tuple[str, list[dict[str, str]]]] = []
    monkeypatch.setattr(TelegramBotConnector, "delete_my_commands", lambda self, scope=None: deleted_scopes.append(scope))
    monkeypatch.setattr(TelegramBotConnector, "set_default_commands", lambda self, cmds: captured.append(cmds))
    monkeypatch.setattr(TelegramBotConnector, "set_private_commands", lambda self, cmds: captured.append(cmds))
    group_cmds: list[list[dict[str, str]]] = []
    monkeypatch.setattr(TelegramBotConnector, "set_group_commands", lambda self, cmds: group_cmds.append(cmds))
    monkeypatch.setattr(TelegramBotConnector, "set_chat_commands", lambda self, cid, cmds: chat_cmds.append((str(cid), cmds)))
    res = remote.post("/api/v1/telegram/commands/sync", headers=_owner_headers(db))
    assert res.status_code == 200
    assert "/myid" in res.json()["message"]
    assert {"type": "all_group_chats"} in deleted_scopes
    assert {"type": "all_private_chats"} in deleted_scopes
    assert [cmd["command"] for cmd in captured[0]] == ["start", "menu", "myid", "balance", "accounts", "nap", "stopads", "ext"]
    assert any(c["command"] == "menu" for _, cmds in chat_cmds for c in cmds)
    assert [c["command"] for c in group_cmds[0]] == ["menu"]


# --------------------------------------------------------------------- phân quyền nhân viên theo phạm vi khách hàng
def _staff_scope_config(db, admin_id: str, staff_ids: list[str], scope_map: dict):
    import json
    cfg = TelegramBotConfig(
        admin_chat_id=admin_id,
        allowed_chat_ids=", ".join([admin_id, *staff_ids]),
        staff_customer_scope=json.dumps(scope_map),
        is_active=True,
    )
    db.add(cfg)
    db.commit()
    return cfg


def test_nhan_vien_chi_xem_duoc_khach_duoc_gan_va_bi_chan_khach_ngoai_pham_vi(db):
    staff_a = "2001"
    via = _via(db)
    c1 = _customer(db, "Khach Scope 1")
    c2 = _customer(db, "Khach Scope 2")
    acc1 = _account(db, via, c1, "TK Scope 1")
    acc2 = _account(db, via, c2, "TK Scope 2")
    _staff_scope_config(db, STAFF_CHAT, [staff_a], {staff_a: {"name": "Sale A", "customer_ids": [c1.id]}})

    tg = TelegramBotConnector(
        bot_token="x",
        admin_chat_id=STAFF_CHAT,
        allowed_chat_ids=[STAFF_CHAT, staff_a],
        use_mock=True,
    )
    agent = TelegramBotAgent(meta_connector=SpyMeta(), telegram_connector=tg)

    # /tk chỉ hiện TKQC của khách #1
    res_tk = agent.process_update(db, _update(staff_a, "/tk", username="sale_a"))
    assert res_tk["status"] == "processed"
    assert acc1.act_id in _last_text(tg)
    assert acc2.act_id not in _last_text(tg)

    # /khach Khach Scope 2 bị chặn
    agent.process_update(db, _update(staff_a, "/khach Khach Scope 2", username="sale_a"))
    assert "không tìm thấy khách hàng phù hợp trong phạm vi" in _last_text(tg).lower()

    # /khach Khach Scope 1 xem được
    agent.process_update(db, _update(staff_a, "/khach Khach Scope 1", username="sale_a"))
    assert "Khach Scope 1" in _last_text(tg)


def test_nhan_vien_chua_gan_khach_fail_closed_va_cam_xem_quy(db):
    staff_empty = "2002"
    via = _via(db)
    c1 = _customer(db, "Khach Bi Mat Scope")
    _account(db, via, c1, "TK Bi Mat Scope")
    _staff_scope_config(db, STAFF_CHAT, [staff_empty], {staff_empty: {"name": "Sale Moi", "customer_ids": []}})

    tg = TelegramBotConnector(
        bot_token="x",
        admin_chat_id=STAFF_CHAT,
        allowed_chat_ids=[STAFF_CHAT, staff_empty],
        use_mock=True,
    )
    agent = TelegramBotAgent(meta_connector=SpyMeta(), telegram_connector=tg)

    agent.process_update(db, _update(staff_empty, "/tk", username="sale_moi"))
    assert "chưa được phân công phụ trách khách hàng nào" in _last_text(tg).lower()

    res_treasury = agent.process_update(db, _update(staff_empty, "/binance", username="sale_moi"))
    assert res_treasury["status"] == "rejected"
    assert "không có quyền xem quỹ" in _last_text(tg).lower()


def test_staff_menu_va_callback_query_kem_huong_dan_buoc_tiep_theo(db):
    staff_a = "2003"
    via = _via(db)
    c1 = _customer(db, "Khach Menu 1")
    c2 = _customer(db, "Khach Menu 2")
    acc1 = _account(db, via, c1, "TK Menu 1")
    acc1.status_dot = "LIVE"
    acc2 = _account(db, via, c2, "TK Menu 2")
    acc2.status_dot = "LIVE"
    db.commit()

    _staff_scope_config(db, STAFF_CHAT, [staff_a], {staff_a: {"name": "Sale Menu", "customer_ids": [c1.id]}})
    tg = TelegramBotConnector(
        bot_token="x",
        admin_chat_id=STAFF_CHAT,
        allowed_chat_ids=[STAFF_CHAT, staff_a],
        use_mock=True,
    )
    agent = TelegramBotAgent(meta_connector=SpyMeta(), telegram_connector=tg)

    # /start hiển thị menu nhân viên 4 nút
    res_start = agent.process_update(db, _update(staff_a, "/start", username="sale_menu"))
    assert res_start["status"] == "processed"
    menu_msg = tg.sent_messages[-1]
    assert "MENU NHÂN VIÊN" in menu_msg["text"]
    assert len(menu_msg["reply_markup"]["inline_keyboard"]) == 5

    # Bước 1: staff:live chỉ liệt kê khách trong phạm vi, chưa kèm TKQC
    cb_live = {
        "update_id": next(_seq) + 5_000_000,
        "callback_query": {
            "id": "cb_live_1",
            "from": {"id": int(staff_a), "username": "sale_menu", "first_name": "Sale"},
            "message": {"chat": {"id": int(staff_a), "type": "private"}},
            "data": "staff:live",
        },
    }
    agent.process_update(db, cb_live)
    picker = tg.sent_messages[-1]
    offered = [b["callback_data"] for row in picker["reply_markup"]["inline_keyboard"] for b in row]
    assert f"staff:live:c:{acc1.customer_id}" in offered and f"staff:live:c:{c2.id}" not in offered
    assert acc1.act_id not in picker["text"]
    assert picker["reply_markup"]["inline_keyboard"][-1][0]["callback_data"] == "staff:menu"

    # Bước 2: chọn khách -> TKQC LIVE của đúng khách đó
    cb_pick = {**cb_live, "update_id": next(_seq) + 5_000_000,
               "callback_query": {**cb_live["callback_query"], "id": "cb_live_2", "data": f"staff:live:c:{acc1.customer_id}"}}
    agent.process_update(db, cb_pick)
    live_msg = tg.sent_messages[-1]
    assert acc1.act_id in live_msg["text"]
    assert acc2.act_id not in live_msg["text"]

    # Bấm callback khách ngoài phạm vi staff:cust:<c2.id> bị từ chối
    cb_other = {
        "update_id": next(_seq) + 5_000_000,
        "callback_query": {
            "id": "cb_other_2",
            "from": {"id": int(staff_a), "username": "sale_menu", "first_name": "Sale"},
            "message": {"chat": {"id": int(staff_a), "type": "private"}},
            "data": f"staff:cust:{c2.id}",
        },
    }
    agent.process_update(db, cb_other)
    assert "ngoài phạm vi" in _last_text(tg).lower()


def test_group_chat_kiem_tra_from_user_id_nhan_vien(db):
    group_id = "-100555666777"
    stranger_id = 888999
    tg = TelegramBotConnector(
        bot_token="x",
        admin_chat_id=STAFF_CHAT,
        allowed_chat_ids=[STAFF_CHAT, group_id],
        use_mock=True,
    )
    agent = TelegramBotAgent(meta_connector=SpyMeta(), telegram_connector=tg)
    res = agent.process_update(
        db,
        _update(group_id, "/tk", username="stranger", chat_type="supergroup", sender_id=stranger_id),
    )
    assert res["status"] == "rejected"
    assert res["reason"] == "unauthorized"


def test_group_messages_never_trigger_ai_or_reply(db, monkeypatch):
    """D-081: Tin thường/media trong group/supergroup (mọi vai trò) KHÔNG gọi AI Copilot và bot KHÔNG trả lời."""
    from app.services.ai import orchestrator as orch

    ai_calls: list = []
    monkeypatch.setattr(
        orch.AIOrchestrator, "process_chat",
        lambda self, **kw: ai_calls.append(kw) or {"reply": "Chào bạn! Tôi là AI Copilot của FBP ADS..."},
    )
    agent, tg, _ = _agent()  # admin_chat_id = STAFF_CHAT
    group_id = _chat_id()
    staff_sender = _chat_id()
    tg.allowed_chat_ids.update({group_id, staff_sender})  # staff cần cả group + người gửi trong whitelist
    cust_chat = _chat_id()
    _customer(db, "Khach Trong Nhom", cust_chat, "khach_trong_nhom")

    normal_group_messages = [
        _update(group_id, "Chào shop, hôm nay chạy sao rồi", chat_type="supergroup", sender_id=STAFF_CHAT),   # Admin
        _update(group_id, "bên mình đang xử lý nhé", chat_type="supergroup", sender_id=staff_sender),          # Staff
        _update(group_id, "cho em hỏi số dư", chat_type="group", sender_id=cust_chat),                         # Khách đã liên kết
        _update(group_id, "còn ai không trả lời giúp", chat_type="group", sender_id=_chat_id()),               # Người ngoài
        _update(group_id, "@adsos_manager_bot trả lời đi", chat_type="supergroup", sender_id=STAFF_CHAT),      # mention/reply Admin
    ]
    before = len(tg.sent_messages)
    for update in normal_group_messages:
        res = agent.process_update(db, update)
        assert res["status"] in ("ignored_group_message", "rejected", "group_update"), res

    assert ai_calls == []                      # AI Copilot không bao giờ được gọi trong nhóm
    assert len(tg.sent_messages) == before     # bot không gửi bất kỳ tin phản hồi nào vào nhóm
