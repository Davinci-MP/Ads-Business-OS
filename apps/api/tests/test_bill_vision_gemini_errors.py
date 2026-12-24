"""AI bóc bill: model mặc định hiện hành, fallback khi 404, log lỗi gốc của Google (không lộ khóa API)."""
import json
import logging

import httpx
import pytest

from app.core.config import Settings
from app.services import telegram_bill_ai as bill

KEY = "AIzaSyFAKE-KEY-FOR-TEST-0123456789abcd"
OK_BODY = {"candidates": [{"content": {"parts": [{"text": json.dumps({"is_bill": True, "amount": "1500000"})}]}}]}


def _resp(status, body):
    return httpx.Response(status, json=body, request=httpx.Request("POST", "https://x"))


def _google(status, message, code_status):
    return _resp(status, {"error": {"code": status, "message": message, "status": code_status}})


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def install(by_model):
        def fake_post(url, **kw):
            model = url.split("/models/")[1].split(":")[0]
            seen.append((model, kw["headers"]))
            return by_model[model]
        monkeypatch.setattr(bill.httpx, "post", fake_post)
    return seen, install


@pytest.fixture
def logs(monkeypatch):
    records = []

    class H(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())
    h = H()
    monkeypatch.setattr(bill.logger, "disabled", False)
    bill.logger.addHandler(h)
    bill.logger.setLevel(logging.INFO)
    yield records
    bill.logger.removeHandler(h)


def _analyze(model):
    return bill.GeminiBillVision(KEY, model).analyze(image=b"x", mime="image/png", text="ck")


def test_default_model_is_current_and_overridable_by_env(monkeypatch):
    assert Settings.model_fields["gemini_model"].default == "gemini-2.5-flash"
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.5-pro")
    assert Settings(_env_file=None).gemini_model == "gemini-2.5-pro"
    from app.services.app_settings import REGISTRY
    spec = next(x for x in REGISTRY if x.key == "GEMINI_MODEL")
    assert spec.placeholder == "gemini-2.5-flash" and spec.target == ("settings", "gemini_model")


def test_model_404_falls_back_to_current_model_and_succeeds(calls, logs):
    seen, install = calls
    install({"gemini-3-flash-preview": _google(404, f"models/gemini-3-flash-preview is not found for API version v1beta", "NOT_FOUND"),
             "gemini-2.5-flash": _resp(200, OK_BODY)})
    assert _analyze("gemini-3-flash-preview")["amount"] == "1500000"
    assert [m for m, _ in seen] == ["gemini-3-flash-preview", "gemini-2.5-flash"]
    assert all(h["x-goog-api-key"] == KEY for _, h in seen)
    assert any("HTTP 404 model=gemini-3-flash-preview: NOT_FOUND: models/gemini-3-flash-preview is not found" in m for m in logs)


def test_models_prefix_is_normalized(calls):
    seen, install = calls
    install({"gemini-2.5-flash": _resp(200, OK_BODY)})
    assert _analyze("models/gemini-2.5-flash")["is_bill"] is True and seen[0][0] == "gemini-2.5-flash"


def test_all_404_error_message_contains_google_reason_and_logs_each_attempt_without_key(calls, logs):
    seen, install = calls
    msg = f"models/x is not found. key={KEY}"  # Google không trả khóa, nhưng nếu lỡ có thì phải bị che
    install({m: _google(404, msg, "NOT_FOUND") for m in ("gemini-3-flash-preview", *bill.BILL_FALLBACK_MODELS)})
    with pytest.raises(bill.BillVisionError) as exc:
        _analyze("gemini-3-flash-preview")
    text = str(exc.value)
    assert text.startswith("Gemini không khả dụng (HTTP 404: NOT_FOUND: models/x is not found") and KEY not in text
    assert len([m for m in logs if "HTTP 404" in m]) == 3
    assert not any(KEY in m for m in logs) and any("***" in m for m in logs)


@pytest.mark.parametrize("status,code_status,message", [
    (400, "INVALID_ARGUMENT", "Unable to process input image."),
    (403, "PERMISSION_DENIED", "Method doesn't allow unregistered callers."),
])
def test_non_retry_http_error_raises_immediately_with_google_message(calls, logs, status, code_status, message):
    seen, install = calls
    install({"gemini-2.5-flash": _google(status, message, code_status)})
    with pytest.raises(bill.BillVisionError) as exc:
        _analyze("gemini-2.5-flash")
    assert f"HTTP {status}: {code_status}: {message}" in str(exc.value)
    assert len(seen) == 1                      # không thử model khác với lỗi không phải 404/429/503
    assert any(f"HTTP {status} model=gemini-2.5-flash: {code_status}: {message}" in m for m in logs)


def test_429_tries_next_model_and_non_json_body_is_handled(calls, logs):
    seen, install = calls
    install({"gemini-2.5-flash": _google(429, "Resource has been exhausted (e.g. check quota).", "RESOURCE_EXHAUSTED"),
             "gemini-2.0-flash": httpx.Response(503, text="upstream down", request=httpx.Request("POST", "https://x"))})
    with pytest.raises(bill.BillVisionError) as exc:
        _analyze("gemini-2.5-flash")
    assert "HTTP 503: upstream down" in str(exc.value)
    assert [m for m, _ in seen] == ["gemini-2.5-flash", "gemini-2.0-flash"]
    assert any("RESOURCE_EXHAUSTED: Resource has been exhausted" in m for m in logs)
