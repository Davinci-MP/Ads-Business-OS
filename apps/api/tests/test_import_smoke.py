"""Smoke test tự động import toàn bộ module trong `app` để chặn sớm NameError / ImportError / SyntaxError."""

from __future__ import annotations

import importlib
import pkgutil

import app
from app.services.customer_sheets import _extract_gid_from_url


def test_import_all_app_modules_without_errors():
    """Đảm bảo `app.main` và toàn bộ submodule dưới `app` import sạch trên Python hiện hành."""
    main_mod = importlib.import_module("app.main")
    assert hasattr(main_mod, "app")

    imported_count = 0
    errors: list[str] = []
    for mod_info in pkgutil.walk_packages(app.__path__, prefix="app."):
        try:
            importlib.import_module(mod_info.name)
            imported_count += 1
        except Exception as exc:
            errors.append(f"{mod_info.name}: {type(exc).__name__}: {exc}")

    assert not errors, "Lỗi import module:\n" + "\n".join(errors)
    assert imported_count >= 100


def test_customer_sheets_extract_gid_smoke():
    assert _extract_gid_from_url("https://docs.google.com/spreadsheets/d/abc/edit#gid=999") == 999
    assert _extract_gid_from_url("https://docs.google.com/spreadsheets/d/abc/edit?gid=123") == 123
    assert _extract_gid_from_url("https://docs.google.com/spreadsheets/d/abc/edit") is None
