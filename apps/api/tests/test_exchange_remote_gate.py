"""Cổng ví/sàn: mặc định chỉ loopback; ADSOS_EXCHANGE_ALLOW_REMOTE mở server nhưng vẫn bắt token."""

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.api.v1.wallets import _guard_local
from app.core.config import settings

TOKEN = "W" * 40  # mã quản trị ≥32 ký tự


def _request(host: str, headers: dict | None = None) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request({
        "type": "http", "http_version": "1.1", "method": "GET", "scheme": "https",
        "path": "/api/v1/wallets", "raw_path": b"/api/v1/wallets", "query_string": b"",
        "headers": raw, "client": (host, 55555), "server": ("api", 443),
    })


@pytest.fixture()
def admin_token(monkeypatch):
    monkeypatch.setattr(settings, "exchange_admin_token", TOKEN)
    monkeypatch.setattr(settings, "exchange_ui_origins", "https://ads.vextech.vn")


def test_mac_dinh_chan_non_local(admin_token, monkeypatch):
    monkeypatch.setattr(settings, "exchange_allow_remote", False)
    with pytest.raises(HTTPException) as exc:
        _guard_local(_request("203.0.113.5", {"x-adsos-wallet-token": TOKEN}))
    assert exc.value.status_code == 404  # không lộ sự tồn tại endpoint


def test_local_van_qua_khi_tat_co(admin_token, monkeypatch):
    monkeypatch.setattr(settings, "exchange_allow_remote", False)
    _guard_local(_request("127.0.0.1", {"x-adsos-wallet-token": TOKEN}))  # không raise


def test_bat_co_cho_non_local_khi_du_token_va_origin(admin_token, monkeypatch):
    monkeypatch.setattr(settings, "exchange_allow_remote", True)
    _guard_local(_request("203.0.113.5", {
        "x-adsos-wallet-token": TOKEN, "origin": "https://ads.vextech.vn",
    }))  # không raise


def test_bat_co_nhung_token_sai_van_401(admin_token, monkeypatch):
    monkeypatch.setattr(settings, "exchange_allow_remote", True)
    with pytest.raises(HTTPException) as exc:
        _guard_local(_request("203.0.113.5", {"x-adsos-wallet-token": "sai", "origin": "https://ads.vextech.vn"}))
    assert exc.value.status_code == 401


def test_bat_co_nhung_origin_la_bi_403(admin_token, monkeypatch):
    monkeypatch.setattr(settings, "exchange_allow_remote", True)
    with pytest.raises(HTTPException) as exc:
        _guard_local(_request("203.0.113.5", {"x-adsos-wallet-token": TOKEN, "origin": "https://evil.example"}))
    assert exc.value.status_code == 403


def test_bat_co_nhung_chua_dat_admin_token_503(monkeypatch):
    monkeypatch.setattr(settings, "exchange_allow_remote", True)
    monkeypatch.setattr(settings, "exchange_admin_token", "ngan")  # < 32 ký tự
    with pytest.raises(HTTPException) as exc:
        _guard_local(_request("203.0.113.5"))
    assert exc.value.status_code == 503
