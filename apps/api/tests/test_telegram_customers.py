"""Telegram cho khách hàng: cách ly dữ liệu, cổng xác thực endpoint, webhook tự tạo secret, polling không cướp bot."""

import itertools

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.meta import MetaAPIError, MetaAdsConnector
from app.connectors.telegram import TelegramBotConnector
from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.db import get_db
from app.jobs.telegram_polling import remote_webhook_blocks_polling
from app.main import app
from app.models.customer import Customer
from app.models.staff import StaffUser
from app.models.telegram import TelegramBotConfig
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.ai.tools.base import ToolContext
from app.services.ai.tools.customer_tools import customer_get_my_ad_accounts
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
    res = agent.process_update(db, _update(chat, "xin chào"))
    assert res["status"] == "rejected" and res["reason"] == "unauthorized"
    text = _last_text(tg)
    assert "Từ chối truy cập" in text and chat in text
    assert "ADSOS_" not in text  # không lộ tên biến môi trường nội bộ cho khách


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
    saved = _account(db, _via(db), customer, "TK da dong bo USD", amount_spent=123.45)

    def unexpected_call(*args):
        pytest.fail("/tk phải ưu tiên dữ liệu TKQC đã đồng bộ")

    monkeypatch.setattr(meta, "get_ad_accounts", unexpected_call)
    monkeypatch.setattr(meta, "get_ad_account_billing_health", unexpected_call)
    assert agent.process_update(db, _update(STAFF_CHAT, "/tk"))["status"] == "processed"
    assert saved.act_id in _last_text(tg) and "123.45 USD" in _last_text(tg)
    assert "dữ liệu đồng bộ đã lưu" in _last_text(tg)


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
    tg.allowed_chat_ids.add(chat_a)
    account = _account(db, _via(db), customer, "TK da gan")
    missing_username = _update(chat_a, "/tk", username="khach_xac_minh")
    del missing_username["message"]["from"]["username"]

    for update in (
        _update(chat_a, "/tk", username="khach_khac"),
        _update(chat_b, "/tk", username="khach_xac_minh"),
        _update(chat_a, "/tk", username="khach_xac_minh", chat_type="supergroup"),
        _update(chat_a, "/tk", username="khach_xac_minh", sender_id=chat_b),
        missing_username,
    ):
        assert agent.process_update(db, update)["status"] == "rejected"
        assert account.act_id not in _last_text(tg)
    db.refresh(customer)
    assert (customer.telegram_chat_id, customer.telegram_username) == (chat_a, "khach_xac_minh")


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


def test_khach_chat_tu_do_di_qua_ai_voi_quyen_khach(db, monkeypatch):
    from app.services.ai.orchestrator import AIOrchestrator

    captured = {}

    def fake_chat(self, **kwargs):
        captured.update(kwargs)
        return {"reply": "Xin chào từ trợ lý"}

    monkeypatch.setattr(AIOrchestrator, "process_chat", fake_chat)
    agent, tg, _ = _agent()
    chat = _chat_id()
    _customer(db, "Khach E", chat)
    res = agent.process_update(db, _update(chat, "xin chao ban"))
    assert res["status"] == "processed" and _last_text(tg) == "Xin chào từ trợ lý"
    assert captured["role"] == "customer" and captured["telegram_chat_id"] == chat
    assert captured["telegram_username"] == f"khach_{chat}"


def test_loi_noi_bo_khong_ro_ri_cho_khach(db, monkeypatch):
    agent, tg, _ = _agent()
    chat = _chat_id()
    _customer(db, "Khach F", chat)
    monkeypatch.setattr(TelegramBotAgent, "_customer_accounts_text",
                        lambda self, session, customer: (_ for _ in ()).throw(RuntimeError("duong-dan-noi-bo C:/secret")))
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
    assert getattr(remote, method)(path).status_code == 403
    assert getattr(remote, method)(path, headers=_owner_headers(db)).status_code == 200


def test_dispatch_khong_con_tin_chat_id_tu_khai(remote, db):
    # Trước đây chỉ cần biết một chat_id nằm trong whitelist là chạy được lệnh quản trị.
    res = remote.post("/api/v1/telegram/dispatch", json={"command": "/khoatk act_1", "chat_id": STAFF_CHAT, "actor": "ke_xau"})
    assert res.status_code == 403
    ok = remote.post("/api/v1/telegram/dispatch", json={"command": "/help", "actor": "owner"}, headers=_owner_headers(db))
    assert ok.status_code == 200


def test_webhook_van_chi_nhan_khi_dung_secret(remote):
    assert remote.post("/api/v1/telegram/webhook", json={}).status_code == 403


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
