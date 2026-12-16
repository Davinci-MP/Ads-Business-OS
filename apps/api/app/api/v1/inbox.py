"""Live Chat 2 chiều (D-102). Mọi route yêu cầu Admin hoặc Staff có can_send_telegram; phạm vi kiểm ở service."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import get_current_staff, has_permission, is_admin_staff
from app.db import SessionLocal, get_db
from app.models.staff import StaffUser
from app.models.push import PushSubscription
from app.services import inbox as svc
from app.services import push_notify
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


class NoteBody(BaseModel):
    note: str = Field("", max_length=svc._MAX_NOTE)


@router.patch("/customers/{customer_id}/note")
def save_note(customer_id: int, body: NoteBody, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _guard(lambda: svc.save_internal_note(db, user, customer_id, body.note))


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


# ------------------------------------------------------------------ Web Push (D-106)

class PushKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=256)


class PushSubscribeBody(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    keys: PushKeys

    @field_validator("endpoint")
    @classmethod
    def _https(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("Endpoint Web Push phải là HTTPS.")
        return value


class PushUnsubscribeBody(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)


@router.get("/push/vapid-public-key")
def push_public_key(user: StaffUser = Depends(inbox_user)) -> dict[str, Any]:
    return {"enabled": push_notify.enabled(), "public_key": push_notify.public_key()}


@router.post("/push/subscribe")
def push_subscribe(body: PushSubscribeBody, request: Request, user: StaffUser = Depends(inbox_user),
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    if not push_notify.enabled():
        raise HTTPException(503, "Máy chủ chưa bật Web Push (thiếu khóa VAPID).")
    ua = (request.headers.get("user-agent") or "")[:500] or None
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if sub is None:
        sub = PushSubscription(endpoint=body.endpoint, user_id=user.id, p256dh=body.keys.p256dh, auth=body.keys.auth)
        db.add(sub)
    # Cùng trình duyệt đổi người dùng: gán lại cho user mới và bật lại.
    sub.user_id, sub.p256dh, sub.auth, sub.user_agent = user.id, body.keys.p256dh, body.keys.auth, ua
    sub.token_version, sub.is_active, sub.last_error = int(user.token_version or 1), True, None
    db.commit()
    return {"subscribed": True}


@router.post("/push/unsubscribe")
def push_unsubscribe(body: PushUnsubscribeBody, user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, int]:
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint,
                                                   PushSubscription.user_id == user.id))
    if sub is None:
        return {"removed": 0}
    db.delete(sub)
    db.commit()
    return {"removed": 1}


@router.post("/push/test")
def push_test(user: StaffUser = Depends(inbox_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    if not push_notify.enabled():
        return {"enabled": False, "sent": 0, "failed": 0}
    subs = db.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id,
                                                     PushSubscription.is_active.is_(True))).all()
    payload = {"title": "Thông báo thử", "body": "Web Push của Hộp thư đang hoạt động.", "chat_id": "",
               "url": "/inbox", "tag": "inbox-test"}
    return {"enabled": True, **push_notify.send_to(db, list(subs), payload), "devices": len(subs)}
