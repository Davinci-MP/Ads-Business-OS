"""API Endpoints cho AI Copilot (Web CRM) dùng chung AI Orchestrator."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import get_current_staff
from app.db import get_db
from app.models.staff import StaffUser
from app.services.ai.orchestrator import AIOrchestrator
from app.services.ai.providers.multi import test_ai_provider_profile
from app.services.ai.tools.staff_tools import STAFF_TOOLS
from app.services.app_settings import AppSettingsError, get_ai_providers_config, set_ai_providers_config

router = APIRouter(prefix="/copilot", tags=["ai-copilot"])
ai_router = APIRouter(prefix="/ai", tags=["ai-providers"])


def _require_owner_or_admin(current_staff: StaffUser) -> None:
    if (current_staff.role or "").strip().upper() not in ("OWNER", "ADMIN"):
        raise HTTPException(status_code=403, detail="Chỉ OWNER hoặc ADMIN mới có quyền quản lý API Key AI.")


class CopilotChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000, description="Nội dung câu hỏi hoặc yêu cầu")
    history: list[dict[str, str]] = Field(default_factory=list, description="Lịch sử các lượt chat trước")


class CopilotChatResponse(BaseModel):
    reply: str
    tools_used: list[str] = Field(default_factory=list)
    provider: str = ""
    status: str = "success"


class CopilotStatusResponse(BaseModel):
    provider: str
    model: str
    is_configured: bool
    app_env: str
    staff_tools_count: int
    staff_tools: list[str]


@router.get("/status", response_model=CopilotStatusResponse)
def get_copilot_status() -> dict[str, Any]:
    """Kiểm tra cấu hình LLM Provider, Model và danh mục STAFF_TOOLS sẵn có."""
    provider_name = settings.llm_provider.lower()
    if provider_name == "ollama":
        model_name = settings.ollama_model
        is_configured = True
    else:
        model_name = settings.gemini_model
        is_configured = bool(settings.gemini_api_key)

    return {
        "provider": provider_name,
        "model": model_name,
        "is_configured": is_configured,
        "app_env": settings.app_env,
        "staff_tools_count": len(STAFF_TOOLS),
        "staff_tools": list(STAFF_TOOLS.keys()),
    }


@router.post("/chat", response_model=CopilotChatResponse)
def copilot_chat_endpoint(
    req: CopilotChatRequest,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Gửi câu hỏi từ Web CRM Copilot Drawer tới AI Orchestrator với STAFF_TOOLS."""
    orchestrator = AIOrchestrator()
    res = orchestrator.process_chat(
        db=db,
        message=req.message,
        role="staff",
        history=req.history,
        staff_user_id=current_staff.id,
        staff_username=current_staff.username,
        staff_role=current_staff.role,
        allowed_customer_ids=(
            current_staff.assigned_customer_ids
            if current_staff.role not in ("OWNER", "ADMIN") and current_staff.assigned_customer_ids is not None
            else None
        ),
    )
    return {
        "reply": res.get("reply", "Không có nội dung phản hồi."),
        "tools_used": res.get("tools_used", []),
        "provider": res.get("provider", settings.llm_provider),
        "status": res.get("status", "success"),
    }


class AIProviderProfileIn(BaseModel):
    id: Optional[str] = None
    label: str = Field(..., min_length=1, max_length=100)
    provider: str = Field(..., description="gemini | openai | anthropic | openai_compatible")
    model: str = Field(default="", max_length=120)
    api_key: str = Field(default="", max_length=500)
    base_url: str = Field(default="", max_length=300)
    enabled: bool = True
    priority: int = 1


class AIProvidersUpdateRequest(BaseModel):
    profiles: list[AIProviderProfileIn] = Field(default_factory=list)


@ai_router.get("/providers")
def list_ai_providers(
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Lấy danh sách cấu hình Multi-AI Provider (đã che API Key, chỉ OWNER/ADMIN)."""
    _require_owner_or_admin(current_staff)
    return {"profiles": get_ai_providers_config(db, include_secrets=False)}


@ai_router.put("/providers")
def update_ai_providers(
    req: AIProvidersUpdateRequest,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Lưu danh sách cấu hình Multi-AI Provider mã hóa Fernet (chỉ OWNER/ADMIN)."""
    _require_owner_or_admin(current_staff)
    try:
        saved = set_ai_providers_config(
            db,
            [p.model_dump() for p in req.profiles],
            updated_by=current_staff.username,
        )
    except AppSettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"profiles": saved}


@ai_router.post("/providers/{profile_id}/test")
def test_ai_provider_endpoint(
    profile_id: str,
    current_staff: StaffUser = Depends(get_current_staff),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Kiểm tra kết nối nhanh 1 profile AI theo id (không trả raw api_key)."""
    _require_owner_or_admin(current_staff)
    profiles = get_ai_providers_config(db, include_secrets=True)
    target = next((p for p in profiles if p["id"] == profile_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy profile AI.")
    return test_ai_provider_profile(target)
