"""Broker sự kiện Live Chat (D-102): in-process, 1 worker uvicorn.

Điều kiện triển khai: `adsos-api` chạy 1 tiến trình uvicorn (Dockerfile không đặt --workers; APScheduler cũng chạy cùng
tiến trình). Nhiều worker cần PostgreSQL LISTEN/NOTIFY hoặc Redis — CHƯA triển khai.
Sự kiện chỉ chứa đoạn xem trước ngắn; mỗi người đăng ký chỉ nhận chat_id nằm trong phạm vi của họ.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Optional

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 20.0
ACCESS_REFRESH_SECONDS = 60.0
QUEUE_SIZE = 200


@dataclass
class ChatAccess:
    """Phạm vi chat_id của 1 người dùng. Admin thấy tất cả."""

    is_admin: bool = False
    chat_ids: frozenset[str] = frozenset()

    def allows(self, chat_id: str) -> bool:
        return self.is_admin or str(chat_id) in self.chat_ids


@dataclass(eq=False)
class Subscriber:
    user_id: int
    access: ChatAccess
    loop: asyncio.AbstractEventLoop
    queue: "asyncio.Queue[dict[str, Any]]" = field(default_factory=lambda: asyncio.Queue(maxsize=QUEUE_SIZE))
    overflowed: bool = False

    def _put(self, event: dict[str, Any]) -> None:
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True  # Bỏ sự kiện, client sẽ nhận "resync" và tải lại danh sách.


class InboxBroker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: set[Subscriber] = set()

    def subscribe(self, user_id: int, access: ChatAccess) -> Subscriber:
        sub = Subscriber(user_id=user_id, access=access, loop=asyncio.get_running_loop())
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    def has_subscribers(self) -> bool:
        return bool(self._subs)

    def publish(self, event: dict[str, Any]) -> int:
        """Thread-safe (webhook chạy trong threadpool). Trả số người nhận."""
        chat_id = str(event.get("chat_id") or "")
        with self._lock:
            targets = [s for s in self._subs if s.access.allows(chat_id)]
        delivered = 0
        for sub in targets:
            try:
                sub.loop.call_soon_threadsafe(sub._put, event)
                delivered += 1
            except RuntimeError:  # loop đã đóng
                self.unsubscribe(sub)
        return delivered


broker = InboxBroker()


def message_event(row: Any, sender_name: Optional[str] = None) -> dict[str, Any]:
    text = (row.text or "").strip()
    if row.chat_id.startswith("-") and text.startswith("[Group ") and "] " in text:
        text = text.split("] ", 1)[1].strip()
    if not text and getattr(row, "media_type", None):
        text = "[Ảnh]" if row.media_type == "photo" else f"[{row.media_type}]"
    return {
        "type": "message",
        "chat_id": str(row.chat_id),
        "message_id": row.id,
        "direction": row.direction,
        "preview": text[:120],
        "sender_name": sender_name or row.sender_display_name or row.username or None,
        "sent_by_user_id": row.sent_by_user_id,
    }


def publish_row(row: Any, seen: Optional[set] = None, sender_name: Optional[str] = None) -> int:
    """Phát ngay sự kiện của 1 dòng đã commit. `seen` (theo từng lần xử lý update) giúp mỗi dòng chỉ phát 1 lần
    dù được phát sớm sau commit hay bởi lưới an toàn cuối process_update."""
    if not broker.has_subscribers():
        return 0
    if seen is not None:
        if row.id in seen:
            return 0
        seen.add(row.id)
    return broker.publish(message_event(row, sender_name))


def publish_messages_after(db: Any, last_id: int, seen: Optional[set] = None) -> int:
    """Phát sự kiện cho mọi tin có id > last_id (dùng sau webhook/polling)."""
    from sqlalchemy import select

    from app.models.telegram import TelegramMessage

    rows = db.scalars(select(TelegramMessage).where(TelegramMessage.id > last_id).order_by(TelegramMessage.id)).all()
    return sum(publish_row(r, seen) for r in rows)


def sse_format(event: dict[str, Any]) -> str:
    return f"event: {event.get('type', 'message')}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


async def event_stream(
    sub: Subscriber,
    is_disconnected: Callable[[], Any],
    refresh_access: Optional[Callable[[], Optional[ChatAccess]]] = None,
    heartbeat: float = HEARTBEAT_SECONDS,
    refresh_every: float = ACCESS_REFRESH_SECONDS,
) -> AsyncIterator[str]:
    """Sinh luồng SSE. refresh_access trả None khi tài khoản bị khóa/đổi token -> đóng luồng."""
    loop = asyncio.get_running_loop()
    next_refresh = loop.time() + refresh_every
    try:
        yield sse_format({"type": "ready"})
        while True:
            if await is_disconnected():
                return
            try:
                event = await asyncio.wait_for(sub.queue.get(), timeout=heartbeat)
                yield sse_format(event)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
            if sub.overflowed:
                sub.overflowed = False
                yield sse_format({"type": "resync"})
            if refresh_access is not None and loop.time() >= next_refresh:
                next_refresh = loop.time() + refresh_every
                access = await loop.run_in_executor(None, refresh_access)
                if access is None:
                    return
                sub.access = access
    finally:
        broker.unsubscribe(sub)
