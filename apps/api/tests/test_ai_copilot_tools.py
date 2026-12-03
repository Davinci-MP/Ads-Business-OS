"""Unit test cho AI Copilot Tools, dữ liệu thật CRM và fallback 429 GeminiProvider."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest

from app.models.customer import Customer
from app.models.sheet_reports import SheetReportSnapshot, SheetReportSource, SheetReportSyncAttempt
from app.models.telegram import TelegramMessage, TopupSubmission
from app.models.via import SyncedAdAccount, ViaProfile
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.providers.base import LLMMessage
from app.services.ai.providers.gemini import GeminiProvider
from app.services.ai.tools.base import ToolContext
from app.services.ai.tools.staff_tools import (
    staff_audit_crm_anomalies,
    staff_get_ad_accounts,
    staff_get_system_overview,
    staff_get_vias_status,
    staff_read_customer_telegram_tasks,
)
from app.services.spend_reconciliation import _save_json_setting
from app.services.via_manager import encrypt_via_credentials


@pytest.fixture
def db(isolated_db):
    return isolated_db


def _make_via(uid: str, name: str, uid_status: str, tok_status: str, ad_cnt: int = 0, bm_cnt: int = 0, page_cnt: int = 0) -> ViaProfile:
    return ViaProfile(
        uid=uid,
        profile_name=name,
        profile_dir=f"profiles/{uid}",
        user_agent="Mozilla/5.0",
        encrypted_credentials=encrypt_via_credentials({"password": "secret", "cookie": "c_user=1"}),
        uid_live_status=uid_status,
        token_status=tok_status,
        ad_account_count=ad_cnt,
        bm_count=bm_cnt,
        page_count=page_cnt,
    )


def test_get_vias_status_returns_live_die_and_assets(db):
    db.add_all([
        _make_via("10001", "VIA Live 1", "LIVE", "ACTIVE", ad_cnt=5, bm_cnt=2, page_cnt=3),
        _make_via("10002", "VIA Die 1", "DIE", "EXPIRED", ad_cnt=1, bm_cnt=0, page_cnt=1),
        _make_via("10003", "VIA New", "UNKNOWN", "NONE", ad_cnt=0, bm_cnt=1, page_cnt=0),
    ])
    db.commit()

    ctx = ToolContext(role="staff", staff_user_id=1, staff_username="owner", staff_role="OWNER")
    res = staff_get_vias_status(db, ctx)

    assert res["status"] == "success"
    assert res["total_profiles"] == 3
    assert res["live_count"] == 1
    assert res["die_count"] == 1
    assert res["unchecked_count"] == 1
    assert res["total_assets"] == {"ad_accounts": 6, "bms": 3, "pages": 4}
    assert len(res["vias"]) == 3
    serialized = str(res)
    assert "c_user=1" not in serialized
    assert "secret" not in serialized


def test_system_overview_and_ad_accounts_read_synced_ad_account_plain_ids(db):
    via = _make_via("20001", "VIA Main", "LIVE", "ACTIVE", ad_cnt=2)
    cust = Customer(name="Khách A", telegram_chat_id="111")
    db.add_all([via, cust])
    db.flush()

    db.add_all([
        SyncedAdAccount(
            via_profile_id=via.id,
            customer_id=cust.id,
            act_id="act_111222333",
            name="TKQC Live",
            status_dot="LIVE",
            account_status=1,
            currency="VND",
            spend_today=1500000.0,
            balance=500000.0,
            threshold_amount=2000000.0,
        ),
        SyncedAdAccount(
            via_profile_id=via.id,
            customer_id=None,
            act_id="act_444555666",
            name="TKQC Die",
            status_dot="DIE",
            account_status=2,
            currency="VND",
            spend_today=0.0,
            balance=0.0,
            threshold_amount=0.0,
        ),
    ])
    db.commit()

    ctx = ToolContext(role="staff", staff_user_id=1, staff_username="owner", staff_role="OWNER")
    overview = staff_get_system_overview(db, ctx)
    assert overview["status"] == "success"
    assert overview["total_ad_accounts"] == 2
    assert overview["live_ad_accounts"] == 1
    assert overview["die_ad_accounts"] == 1
    assert overview["assigned_ad_accounts"] == 1
    assert overview["total_spend_today_vnd"] == 1500000.0
    assert overview["total_balance_vnd"] == 500000.0
    assert overview["total_threshold_vnd"] == 2000000.0

    accounts_res = staff_get_ad_accounts(db, ctx)
    assert accounts_res["status"] == "success"
    assert accounts_res["count"] == 2
    ids = [a["act_id"] for a in accounts_res["ad_accounts"]]
    assert "111222333" in ids
    assert "444555666" in ids
    assert all(not aid.startswith("act_") for aid in ids)


def test_audit_crm_anomalies_and_telegram_tasks(db):
    via_die = _make_via("30001", "VIA Die", "DIE", "EXPIRED")
    cust_ok = Customer(name="Khách Inbox", telegram_chat_id="88801", allow_bot_inbox=True)
    cust_no = Customer(name="Khách Tắt Inbox", telegram_chat_id="88802", allow_bot_inbox=False)
    db.add_all([via_die, cust_ok, cust_no])
    db.flush()

    db.add(
        SyncedAdAccount(
            via_profile_id=via_die.id,
            customer_id=cust_ok.id,
            act_id="act_999888777",
            name="TK Lệch",
            status_dot="LIVE",
            account_status=1,
            currency="VND",
        )
    )

    _save_json_setting(
        db,
        "spend_recon_summary:2026-12",
        {
            str(cust_ok.id): {
                "discrepancy_status": "MISMATCH",
                "net_discrepancy_vnd": "-2500000",
                "abs_discrepancy_vnd": "2500000",
                "mismatched_accounts_count": 1,
                "mismatched_act_ids": ["act_999888777"],
                "discrepancy_summary": "1/1 TKQC · 1 TK lệch",
            }
        },
        actor="test",
    )

    src = SheetReportSource(
        period="2026-12",
        spreadsheet_id="sheet_123",
        name="Sheet T12",
        mapping_version="v1",
        mapping_config={},
        active=True,
    )
    db.add(src)
    db.flush()
    db.add(
        SheetReportSnapshot(
            source_id=src.id,
            read_at=datetime.now(timezone.utc),
            mapping_version="v1",
            mapping_config={},
            quality="PARTIAL",
            report={},
        )
    )
    db.add(
        SheetReportSyncAttempt(
            source_id=src.id,
            status="ERROR",
            error="Timeout",
            trigger="manual",
        )
    )
    db.add(
        TopupSubmission(
            customer_id=cust_ok.id,
            sender_username="leader_a",
            txid="TX999",
            caption="Nạp 50tr",
            status="PENDING",
        )
    )
    db.add_all([
        TelegramMessage(
            chat_id="88801",
            username="khach_ok",
            customer_id=cust_ok.id,
            direction="INBOUND",
            text="Em ơi tăng ngân sách TK lên 20tr giúp anh",
            is_read=False,
        ),
        TelegramMessage(
            chat_id="88801",
            username="khach_ok",
            customer_id=cust_ok.id,
            direction="INBOUND",
            text="Tin cũ đã đọc",
            is_read=True,
        ),
        TelegramMessage(
            chat_id="88802",
            username="khach_no",
            customer_id=cust_no.id,
            direction="INBOUND",
            text="Không bật allow_bot_inbox",
            is_read=False,
        ),
    ])
    db.commit()

    ctx = ToolContext(role="staff", staff_user_id=1, staff_username="staff1", staff_role="STAFF_OPS")
    audit = staff_audit_crm_anomalies(db, ctx, month="2026-12")
    assert audit["status"] == "success"
    assert audit["mismatched_customers_count"] == 1
    assert audit["mismatched_customers"][0]["customer_name"] == "Khách Inbox"
    assert audit["mismatched_customers"][0]["mismatched_account_ids"] == ["999888777"]
    assert audit["via_issues_count"] >= 1
    assert any(v["fb_uid"] == "30001" for v in audit["via_issues"])
    assert audit["sheet_issues_count"] == 1
    assert audit["pending_topups_count"] == 1
    assert audit["pending_topups"][0]["txid"] == "TX999"

    scoped_context = ToolContext(role="staff", staff_role="STAFF_OPS", allowed_customer_ids=[cust_ok.id])
    scoped_audit = staff_audit_crm_anomalies(db, scoped_context, month="2026-12")
    assert scoped_audit["via_issues"] == []
    assert scoped_audit["sheet_issues"] == []
    assert scoped_audit["mismatched_customers_count"] == 1
    assert scoped_audit["pending_topups_count"] == 1

    tasks = staff_read_customer_telegram_tasks(db, ctx)
    assert tasks["status"] == "success"
    assert tasks["count"] == 1
    assert tasks["tasks"][0]["customer_id"] == cust_ok.id
    assert "tăng ngân sách" in tasks["tasks"][0]["text"]

    # Kiểm tra system prompt bảo vệ quyền quỹ công ty với nhân viên thường
    prompt = AIOrchestrator().get_system_prompt("staff", ctx)
    assert "act_" in prompt
    assert "OWNER/ADMIN" in prompt


def test_gemini_provider_429_fallback_and_clean_error(monkeypatch):
    called_urls: list[str] = []

    class MockClientFallback:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, params=None, json=None, headers=None):
            called_urls.append(url)
            if "gemini-3-flash-preview" in url:
                return httpx.Response(
                    429,
                    json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
                )
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "OK fallback"}]}}]},
            )

    monkeypatch.setattr("app.services.ai.providers.gemini.httpx.Client", MockClientFallback)
    provider = GeminiProvider(api_key="AIzaTestKey", model="gemini-3-flash-preview")
    res = provider.chat(messages=[LLMMessage(role="user", content="Hello")])
    assert res.text == "OK fallback"
    assert len(called_urls) == 2
    assert "gemini-3-flash-preview" in called_urls[0]
    assert "gemini-2.5-flash" in called_urls[1]

    # Trường hợp tất cả model đều trả về 429 -> thông báo tiếng Việt gọn, không lộ JSON thô
    all_429_urls: list[str] = []

    class MockClientAll429:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, params=None, json=None, headers=None):
            all_429_urls.append(url)
            return httpx.Response(
                429,
                json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded for raw json"}},
            )

    monkeypatch.setattr("app.services.ai.providers.gemini.httpx.Client", MockClientAll429)
    res_fail = provider.chat(messages=[LLMMessage(role="user", content="Hello")])
    assert len(all_429_urls) == 3
    assert "429" in res_fail.text
    assert "RESOURCE_EXHAUSTED" not in res_fail.text
    assert "Quota exceeded" not in res_fail.text
