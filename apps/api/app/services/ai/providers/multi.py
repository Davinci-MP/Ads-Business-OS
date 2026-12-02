"""Multi-Key & Multi-Provider AI Router tự động xoay vòng khi gặp 429/401/503."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

from app.services.ai.providers.anthropic_provider import AnthropicProvider
from app.services.ai.providers.base import BaseLLMProvider, LLMMessage, LLMResponse
from app.services.ai.providers.gemini import GeminiProvider
from app.services.ai.providers.openai_compat import OpenAICompatibleProvider, RetryableProviderError
from app.services.ai.tools.base import ToolDefinition

logger = logging.getLogger(__name__)


def build_single_provider(profile: dict[str, Any], *, raise_on_retryable: bool = False) -> BaseLLMProvider:
    p_type = str(profile.get("provider") or "gemini").strip().lower()
    api_key = str(profile.get("api_key") or "").strip()
    model = str(profile.get("model") or "").strip()
    base_url = str(profile.get("base_url") or "").strip()

    if p_type == "openai":
        return OpenAICompatibleProvider(
            api_key=api_key,
            model=model or "gpt-4o-mini",
            base_url=base_url or "https://api.openai.com/v1",
        )
    if p_type == "openai_compatible":
        return OpenAICompatibleProvider(
            api_key=api_key,
            model=model or "deepseek-chat",
            base_url=base_url or "https://api.deepseek.com/v1",
        )
    if p_type == "anthropic":
        return AnthropicProvider(
            api_key=api_key,
            model=model or "claude-3-5-sonnet-latest",
            base_url=base_url or "https://api.anthropic.com",
        )
    return GeminiProvider(
        api_key=api_key,
        model=model or "gemini-2.5-flash",
        raise_on_retryable=raise_on_retryable,
    )


class MultiKeyProvider(BaseLLMProvider):
    """Thử tuần tự các AI profile đang enabled theo priority; tự động xoay khi gặp 429/401/403/503."""

    def __init__(self, profiles: list[dict[str, Any]]) -> None:
        self.profiles = [
            p for p in sorted(profiles, key=lambda x: int(x.get("priority", 100)))
            if p.get("enabled", True) and str(p.get("api_key") or "").strip()
        ]
        self.active_model_label: str = ""

    def is_configured(self) -> bool:
        return len(self.profiles) > 0

    def chat(
        self,
        messages: list[LLMMessage],
        tools: Optional[list[ToolDefinition]] = None,
        system_instruction: str = "",
    ) -> LLMResponse:
        if not self.profiles:
            return LLMResponse(
                text="⚠️ Chưa có API Key AI nào được kích hoạt. Vui lòng cấu hình tại Cài đặt → AI Copilot & API Keys."
            )

        saw_429 = False
        last_status: Optional[int] = None
        for prof in self.profiles:
            label = str(prof.get("label") or prof.get("model") or prof.get("provider") or "AI")
            provider = build_single_provider(prof, raise_on_retryable=True)
            try:
                res = provider.chat(messages=messages, tools=tools, system_instruction=system_instruction)
                self.active_model_label = f"{prof.get('provider')}:{prof.get('model')}"
                return res
            except RetryableProviderError as exc:
                last_status = exc.status_code
                if exc.status_code == 429:
                    saw_429 = True
                logger.warning("AI profile '%s' gặp HTTP %s, chuyển sang key/model kế tiếp...", label, exc.status_code)
                continue
            except Exception as exc:
                logger.warning("AI profile '%s' lỗi kết nối (%s), chuyển sang key/model kế tiếp...", label, type(exc).__name__)
                continue

        if saw_429 or last_status == 429:
            return LLMResponse(
                text="⚠️ Toàn bộ API Key / Model AI đều đang chạm hạn mức (429). Vui lòng thử lại sau ít phút hoặc bổ sung thêm key tại Cài đặt."
            )
        return LLMResponse(
            text="❌ Không thể kết nối tới các nhà cung cấp AI đã cấu hình. Vui lòng kiểm tra lại API Key tại Cài đặt."
        )


def test_ai_provider_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Kiểm tra nhanh kết nối tới 1 profile AI (1 ping ngắn, không lưu DB)."""
    start = time.perf_counter()
    provider = build_single_provider(profile, raise_on_retryable=True)
    if not provider.is_configured():
        return {"ok": False, "status": "missing_key", "message": "Chưa nhập API Key.", "latency_ms": 0}
    try:
        res = provider.chat(messages=[LLMMessage(role="user", content="Reply OK only.")])
        elapsed = int((time.perf_counter() - start) * 1000)
        if res.text and not res.text.startswith("❌") and not res.text.startswith("⚠️"):
            return {"ok": True, "status": "connected", "message": "Kết nối thành công.", "latency_ms": elapsed}
        return {"ok": False, "status": "error", "message": res.text or "Không có phản hồi.", "latency_ms": elapsed}
    except RetryableProviderError as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        return {"ok": False, "status": f"http_{exc.status_code}", "message": f"API trả về HTTP {exc.status_code}.", "latency_ms": elapsed}
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        return {"ok": False, "status": "connection_error", "message": f"Lỗi kết nối: {type(exc).__name__}", "latency_ms": elapsed}
