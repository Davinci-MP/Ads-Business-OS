"""Exercise the shared tool through the authenticated Web route and private bot chat."""
import json

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db import get_db
from app.main import app
from app.services.ai.providers.base import LLMResponse, ToolCall
from tests.test_telegram_group_history import GID, OTHER, WATCHED, event, history  # noqa: F401


class HistoryProvider:
    def __init__(self, gid):
        self.gid = gid
        self.result = None

    def chat(self, messages, tools=None, system_instruction=""):
        assert "read_telegram_group_history" in {t.name for t in tools}
        assert "dữ liệu trích dẫn" in system_instruction
        if messages[-1].role != "tool":
            return LLMResponse(tool_calls=[ToolCall(name="read_telegram_group_history", args={"group_chat_id": self.gid})])
        self.result = json.loads(messages[-1].content)
        return LLMResponse(text="Đã kiểm tra lịch sử theo quyền hiện tại.")


@pytest.mark.parametrize("admin,gid,expected", [(True, WATCHED, "success"), (False, GID, "success"), (False, OTHER, "forbidden")])
def test_web_copilot_runs_scoped_history_tool(history, monkeypatch, admin, gid, expected):
    ctx = history
    ctx.agent.process_update(ctx.db, event(gid, 1, "history sentinel"))
    provider = HistoryProvider(gid)
    monkeypatch.setattr("app.services.ai.orchestrator.get_llm_provider", lambda *a, **kw: provider)
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: ctx.db)
    user = ctx.admin if admin else ctx.staff
    client = TestClient(app)
    try:
        response = client.post("/api/v1/copilot/chat", json={"message": "Tóm tắt lịch sử hội thoại nhóm"},
                               headers={"Authorization": "Bearer " + create_access_token(user.id)})
    finally:
        client.close()
    assert response.status_code == 200
    assert "read_telegram_group_history" in response.json()["tools_used"]
    assert provider.result["status"] == expected
    if expected == "forbidden":
        assert provider.result["http_status"] == 403
        assert "history sentinel" not in str(provider.result)
    else:
        assert provider.result["count"] == 1


def test_private_telegram_admin_reads_history_without_posting_to_group(history, monkeypatch):
    ctx = history
    ctx.agent.process_update(ctx.db, event(WATCHED, 1, "company conversation"))
    provider = HistoryProvider(WATCHED)
    monkeypatch.setattr("app.services.ai.orchestrator.get_llm_provider", lambda *a, **kw: provider)
    ctx.agent.process_update(ctx.db, {"update_id": 90001, "message": {
        "message_id": 90001, "chat": {"id": 900, "type": "private"},
        "from": {"id": 900, "first_name": "Admin"}, "text": "Tóm tắt hội thoại nhóm công ty"}})
    assert provider.result["status"] == "success" and provider.result["count"] == 1
    assert ctx.connector.sent_messages and all(m["chat_id"] == "900" for m in ctx.connector.sent_messages)


def test_history_text_is_sanitized_before_llm(history, monkeypatch):
    ctx = history
    fixture_secret = "EAAG" + "x" * 32
    ctx.agent.process_update(ctx.db, event(GID, 1, f"fixture credential {fixture_secret}"))
    provider = HistoryProvider(GID)
    monkeypatch.setattr("app.services.ai.orchestrator.get_llm_provider", lambda *a, **kw: provider)
    ctx.agent.process_update(ctx.db, {"update_id": 90002, "message": {
        "message_id": 90002, "chat": {"id": 900, "type": "private"}, "from": {"id": 900}, "text": "Đọc hội thoại"}})
    assert fixture_secret not in str(provider.result)
    assert "[REDACTED_FB_TOKEN]" in str(provider.result)
