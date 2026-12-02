"""Provider kết nối tới Anthropic Claude Messages API qua HTTPX."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

import httpx

from app.services.ai.providers.base import BaseLLMProvider, LLMMessage, LLMResponse, ToolCall
from app.services.ai.providers.openai_compat import RetryableProviderError
from app.services.ai.tools.base import ToolDefinition

logger = logging.getLogger(__name__)


class AnthropicProvider(BaseLLMProvider):
    def __init__(
        self,
        api_key: str,
        model: str = "claude-3-5-sonnet-latest",
        base_url: str = "https://api.anthropic.com",
        timeout: float = 60.0,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or "claude-3-5-sonnet-latest").strip()
        self.base_url = (base_url or "https://api.anthropic.com").strip().rstrip("/")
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
            raise RetryableProviderError(401, "Thiếu API Key Anthropic")

        api_messages: list[dict[str, Any]] = []
        for msg in messages:
            if msg.role == "user":
                api_messages.append({"role": "user", "content": msg.content or " "})
            elif msg.role in ("assistant", "model"):
                blocks: list[dict[str, Any]] = []
                if msg.content:
                    blocks.append({"type": "text", "text": msg.content})
                if msg.tool_calls:
                    for idx, tc in enumerate(msg.tool_calls):
                        blocks.append({
                            "type": "tool_use",
                            "id": tc.call_id or f"toolu_{idx}",
                            "name": tc.name,
                            "input": tc.args or {},
                        })
                api_messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": " "}]})
            elif msg.role == "tool":
                blocks = []
                if msg.function_responses:
                    for idx, fr in enumerate(msg.function_responses):
                        f_obj = fr.get("functionResponse") or {}
                        resp_content = (f_obj.get("response") or {}).get("content")
                        blocks.append({
                            "type": "tool_result",
                            "tool_use_id": f_obj.get("id") or f"toolu_{idx}",
                            "content": json.dumps(resp_content, ensure_ascii=False),
                        })
                else:
                    blocks.append({
                        "type": "tool_result",
                        "tool_use_id": msg.tool_call_id or "toolu_0",
                        "content": msg.content or "{}",
                    })
                api_messages.append({"role": "user", "content": blocks})

        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 2048,
            "messages": api_messages,
        }
        if system_instruction:
            payload["system"] = system_instruction
        if tools:
            payload["tools"] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters or {"type": "object", "properties": {}},
                }
                for t in tools
            ]

        url = f"{self.base_url}/v1/messages"
        with httpx.Client(timeout=self.timeout) as client:
            res = client.post(
                url,
                json=payload,
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                },
            )

        if res.status_code in (429, 401, 403, 503, 502, 500):
            raise RetryableProviderError(res.status_code, f"HTTP {res.status_code}")
        if res.status_code != 200:
            return LLMResponse(text=f"❌ Lỗi API ({self.model}): HTTP {res.status_code}")

        data = res.json()
        text_parts: list[str] = []
        parsed_calls: list[ToolCall] = []
        for blk in data.get("content") or []:
            if blk.get("type") == "text":
                text_parts.append(blk.get("text") or "")
            elif blk.get("type") == "tool_use":
                parsed_calls.append(
                    ToolCall(
                        name=blk.get("name", ""),
                        args=blk.get("input") or {},
                        call_id=blk.get("id"),
                    )
                )
        return LLMResponse(text="\n".join(text_parts).strip(), tool_calls=parsed_calls, raw=data)
