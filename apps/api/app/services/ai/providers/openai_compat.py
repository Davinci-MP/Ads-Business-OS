"""Provider kết nối tới OpenAI & các API tương thích OpenAI (DeepSeek, OpenRouter, Groq...)."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

import httpx

from app.services.ai.providers.base import BaseLLMProvider, LLMMessage, LLMResponse, ToolCall
from app.services.ai.tools.base import ToolDefinition

logger = logging.getLogger(__name__)


class RetryableProviderError(RuntimeError):
    """Lỗi có thể thử xoay sang key/model dự phòng (429, 401, 403, 503)."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class OpenAICompatibleProvider(BaseLLMProvider):
    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 60.0,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or "gpt-4o-mini").strip()
        self.base_url = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def chat(
        self,
        messages: list[LLMMessage],
        tools: Optional[list[ToolDefinition]] = None,
        system_instruction: str = "",
    ) -> LLMResponse:
        if not self.api_key:
            raise RetryableProviderError(401, "Thiếu API Key OpenAI/Compatible")

        api_messages: list[dict[str, Any]] = []
        if system_instruction:
            api_messages.append({"role": "system", "content": system_instruction})

        for msg in messages:
            if msg.role == "user":
                api_messages.append({"role": "user", "content": msg.content or " "})
            elif msg.role in ("assistant", "model"):
                entry: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": tc.call_id or f"call_{idx}",
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.args or {}, ensure_ascii=False),
                            },
                        }
                        for idx, tc in enumerate(msg.tool_calls)
                    ]
                api_messages.append(entry)
            elif msg.role == "tool":
                if msg.function_responses:
                    for idx, fr in enumerate(msg.function_responses):
                        f_obj = fr.get("functionResponse") or {}
                        resp_content = (f_obj.get("response") or {}).get("content")
                        api_messages.append({
                            "role": "tool",
                            "tool_call_id": f_obj.get("id") or f"call_{idx}",
                            "content": json.dumps(resp_content, ensure_ascii=False),
                        })
                else:
                    api_messages.append({
                        "role": "tool",
                        "tool_call_id": msg.tool_call_id or "call_0",
                        "content": msg.content or "{}",
                    })

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": api_messages,
        }
        if tools:
            payload["tools"] = [t.to_ollama_declaration() for t in tools]

        url = f"{self.base_url}/chat/completions"
        with httpx.Client(timeout=self.timeout) as client:
            res = client.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
            )

        if res.status_code in (429, 401, 403, 503, 502, 500):
            raise RetryableProviderError(res.status_code, f"HTTP {res.status_code}")
        if res.status_code != 200:
            return LLMResponse(text=f"❌ Lỗi API ({self.model}): HTTP {res.status_code}")

        data = res.json()
        choices = data.get("choices") or []
        if not choices:
            return LLMResponse(text="Không nhận được phản hồi từ mô hình.")

        message_obj = choices[0].get("message") or {}
        text = (message_obj.get("content") or "").strip()
        parsed_calls: list[ToolCall] = []
        for tc in message_obj.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                args = {}
            parsed_calls.append(
                ToolCall(
                    name=fn.get("name", ""),
                    args=args,
                    call_id=tc.get("id"),
                )
            )
        return LLMResponse(text=text, tool_calls=parsed_calls, raw=data)
