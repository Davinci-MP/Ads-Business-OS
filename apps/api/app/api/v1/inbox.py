"""Live Chat 2 chiều (D-102). Mọi route yêu cầu Admin hoặc Staff có can_send_telegram; phạm vi kiểm ở service."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.security import get_current_staff, has_permission, is_admin_staff
from app.db import SessionLocal, get_db
from app.models.staff import StaffUser
from app.services import inbox as svc
from app.services import inbox_events
from app.services.telegram_bot import get_configured_telegram_connector

router = APIRouter(prefix="/inbox", tags=["inbox"])


def inbox_user(staff: StaffUser = Depends(get_current_staff)) -> StaffUser:
    if not (is_admin_staff(staff) or has_permission(staff, "can_send_telegram")):
        raise HTTPException(403, "Tài khoản không có quyền dùng Hộp thư Telegram.")
    return staff


def _guard(call):
    try:
        return call()
    except svc.InboxError as exc:
        raise HTTPException(exc.status, exc.detail) from None


class SendBody(BaseModel):
    text: str = Field("", max_length=svc.MAX_TEXT)
    reply_to_message_id: Optional[int] = Field(None, description="id nội bộ (telegram_messages.id) của tin được trả lời")
    image_base64: Optional[str] = Field(None, max_length=8_000_000)
    image_mime: Optional[str] = Field(None, max_length=64)


@router.get("/conversations")
def conversations(q: str = "", unread_only: bool = False, limit: int = 50, offset: int = 0,
                  user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return svc.list_conversations(db, svc.build_access(db, user), q=q[:100], unread_only=unread_only, limit=limit, offset=offset)


@router.get("/contacts")
def contacts(q: str = "", limit: int = 300, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return svc.list_contacts(db, svc.build_access(db, user), q=q[:100], limit=limit)


@router.get("/unread-count")
def unread(user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, int]:
    return svc.unread_count(db, svc.build_access(db, user))


@router.get("/conversations/{chat_id}")
def conversation(chat_id: str, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _guard(lambda: svc.conversation_detail(db, svc.build_access(db, user), chat_id))


@router.get("/conversations/{chat_id}/messages")
def messages(chat_id: str, before_id: Optional[int] = None, after_id: Optional[int] = None, limit: int = 50,
             user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _guard(lambda: svc.list_messages(db, svc.build_access(db, user), chat_id, before_id=before_id, after_id=after_id, limit=limit,
                                            show_bills=is_admin_staff(user)))


@router.post("/conversations/{chat_id}/messages")
def send(chat_id: str, body: SendBody, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    access = svc.build_access(db, user)
    # Kiểm phạm vi trước khi tạo connector/gọi Telegram.
    _guard(lambda: svc.require_chat(db, access, chat_id))
    connector = get_configured_telegram_connector(db)
    return _guard(lambda: svc.send_message(db, access, user, connector, chat_id, text=body.text,
                                           reply_to_message_id=body.reply_to_message_id,
                                           image_base64=body.image_base64, image_mime=body.image_mime))


@router.post("/conversations/{chat_id}/read")
def read(chat_id: str, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, int]:
    return {"marked": _guard(lambda: svc.mark_read(db, svc.build_access(db, user), user, chat_id))}


@router.get("/messages/{message_id}/image")
def image(message_id: int, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> Response:
    access = svc.build_access(db, user)
    connector = get_configured_telegram_connector(db)
    data, mime = _guard(lambda: svc.load_image(db, access, connector, message_id))
    return Response(data, media_type=mime, headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox"})


@router.get("/stream")
async def stream(request: Request, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> StreamingResponse:
    access = svc.build_access(db, user)
    user_id, token_version = user.id, user.token_version
    db.close()  # Không giữ kết nối DB suốt đời luồng SSE.
    sub = inbox_events.broker.subscribe(user_id, access)

    def refresh() -> Optional[inbox_events.ChatAccess]:
        with SessionLocal() as session:
            current = session.get(StaffUser, user_id)
            if current is None or not current.is_active or current.token_version != token_version:
                return None
            if not (is_admin_staff(current) or has_permission(current, "can_send_telegram")):
                return None
            return svc.build_access(session, current)

    return StreamingResponse(
        inbox_events.event_stream(sub, request.is_disconnected, refresh), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"})
