"""Unit test cho forward-fill ngày merge A4:A7, ưu tiên cột F (VND) VIKTOR và Multi-AI Provider."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import httpx
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db import get_db
from app.main import app
from app.models.sheet_reports import SheetReportSnapshot, SheetReportSource
from app.models.staff import StaffUser, hash_password
from app.services.ai.providers.base import LLMMessage
from app.services.ai.providers.multi import MultiKeyProvider
from app.services.dashboard import _sheet_spend_by_act_for_periods
from app.services.sheets_report import _build_customer_report


def test_sheet_forward_fill_merged_dates_and_prioritize_vnd_column(isolated_db):
    db = isolated_db
    src = SheetReportSource(
        period="2026-11",
        spreadsheet_id="sheet_viktor_nov",
        name="Sheet T11",
        mapping_version="v1",
        mapping_config={},
        active=True,
    )
    db.add(src)
    db.flush()

    # Tab VIKTOR giả lập A4:A7 merge ("1/11" ở dòng 4, dòng 5-7 ô A trống), cột E=USD (32.51), cột F=VND (877770)
    tab = {
        "sheet_title": "VIKTOR",
        "column_mapping": {"spend_original": "E", "spend_vnd": "F"},
        "account_rows": [
            {
                "row_number": 4,
                "business_date": None,
                "account_id": "111000111222331",
                "cells": [
                    {"address": "A4", "value": "1/11"},
                    {"address": "E4", "value": 32.51},
                    {"address": "F4", "value": 877770},
                ],
            },
            {
                "row_number": 5,
                "business_date": None,
                "account_id": "111000111222332",
                "cells": [
                    {"address": "A5", "value": None},
                    {"address": "E5", "value": 10},
                    {"address": "F5", "value": 270000},
                ],
            },
            {
                "row_number": 6,
                "business_date": None,
                "account_id": "111000111222333",
                "cells": [
                    {"address": "A6", "value": ""},
                    {"address": "E6", "value": 20},
                    {"address": "F6", "value": 540000},
                ],
            },
            {
                "row_number": 7,
                "business_date": None,
                "account_id": "111000111222334",
                "cells": [
                    {"address": "A7", "value": None},
                    {"address": "E7", "value": 5},
                    {"address": "F7", "value": 135000},
                ],
            },
        ],
    }

    db.add(
        SheetReportSnapshot(
            source_id=src.id,
            read_at=datetime.now(timezone.utc),
            mapping_version="v1",
            mapping_config={},
            quality="READY",
            report={"customers": [tab]},
        )
    )
    db.commit()

    res = _sheet_spend_by_act_for_periods(
        db,
        ["2026-11"],
        range_start=date(2026, 11, 1),
        range_end=date(2026, 11, 1),
        fx_rates={"USD": 27000.0},
    )

    assert res["111000111222331"] == Decimal("877770")
    assert res["111000111222332"] == Decimal("270000")
    assert res["111000111222333"] == Decimal("540000")
    assert res["111000111222334"] == Decimal("135000")


def test_build_customer_report_forward_fills_blank_date_rows():
    meta = {"sheet_id": 1, "title": "VIKTOR"}
    detail = {
        "merges": [],
        "formulas": [],
        "rows": [
            [],
            [],
            ["NGÀY", "TIỀN TỆ", "ID TK", "", "USD", "VND", "PHÍ", "TỔNG", "", "USDT"],
            ["1/12", "USD", "111000111222331", "", 32.51, 877770, 35111, 912881, "", ""],
            ["", "USD", "111000111222332", "", 10, 270000, 10800, 280800, "", ""],
        ],
    }
    report = _build_customer_report(meta, detail, linked_summary_rows=[], source_period="2026-12")
    dates_by_acc = {r["account_id"]: r["business_date"] for r in report["account_rows"]}
    assert dates_by_acc["111000111222331"] == "2026-12-01"
    assert dates_by_acc["111000111222332"] == "2026-12-01"


def test_multi_key_provider_rotates_on_429_and_api_masks_keys(db, monkeypatch):
    # 1. Test MultiKeyProvider xoay key khi Gemini trả 429 -> chuyển sang OpenAI thành công
    called_urls: list[str] = []

    class MockHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, **kwargs):
            called_urls.append(url)
            if "generativelanguage.googleapis.com" in url:
                return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}})
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "OK from OpenAI fallback"}}]},
            )

    monkeypatch.setattr("app.services.ai.providers.gemini.httpx.Client", MockHttpClient)
    monkeypatch.setattr("app.services.ai.providers.openai_compat.httpx.Client", MockHttpClient)

    multi = MultiKeyProvider([
        {"id": "k1", "label": "Gemini 1", "provider": "gemini", "model": "gemini-2.5-flash", "api_key": "AIzaKey1234567890", "enabled": True, "priority": 1},
        {"id": "k2", "label": "OpenAI 2", "provider": "openai", "model": "gpt-4o-mini", "api_key": "sk-test9876543210", "enabled": True, "priority": 2},
    ])
    res = multi.chat([LLMMessage(role="user", content="Hi")])
    assert res.text == "OK from OpenAI fallback"
    assert multi.active_model_label == "openai:gpt-4o-mini"
    assert any("generativelanguage.googleapis.com" in u for u in called_urls)
    assert any("api.openai.com" in u for u in called_urls)

    # 2. Test API /api/v1/ai/providers phân quyền OWNER/ADMIN và che raw api_key
    owner = StaffUser(username="ai_owner", password_hash=hash_password("Pass123!"), role="OWNER", is_active=True)
    staff = StaffUser(username="ai_staff", password_hash=hash_password("Pass123!"), role="STAFF_OPS", is_active=True)
    db.add_all([owner, staff])
    db.commit()

    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    try:
        staff_token = create_access_token(staff.id)
        owner_token = create_access_token(owner.id)

        # Nhân viên thường bị 403
        r_forbid = client.get("/api/v1/ai/providers", headers={"Authorization": f"Bearer {staff_token}"})
        assert r_forbid.status_code == 403

        # Owner lưu & đọc lại không lộ raw api_key
        r_put = client.put(
            "/api/v1/ai/providers",
            headers={"Authorization": f"Bearer {owner_token}"},
            json={
                "profiles": [
                    {
                        "id": "g1",
                        "label": "Gemini Primary",
                        "provider": "gemini",
                        "model": "gemini-2.5-flash",
                        "api_key": "AIzaSySecretKey9999",
                        "enabled": True,
                        "priority": 1,
                    }
                ]
            },
        )
        assert r_put.status_code == 200
        body_text = r_put.text
        assert "AIzaSySecretKey9999" not in body_text
        assert "AIza...9999" in body_text

        r_get = client.get("/api/v1/ai/providers", headers={"Authorization": f"Bearer {owner_token}"})
        assert r_get.status_code == 200
        assert "AIzaSySecretKey9999" not in r_get.text
        assert r_get.json()["profiles"][0]["api_key_masked"] == "AIza...9999"
    finally:
        app.dependency_overrides.clear()
