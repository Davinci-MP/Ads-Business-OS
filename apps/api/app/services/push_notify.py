"""Web Push (VAPID) cho Live Chat /inbox (D-106).

Không có khóa VAPID -> enabled() False, mọi hàm gửi trả về ngay (không lỗi khởi động).
Gửi chạy ở thread riêng sau khi tin đã commit và SSE đã phát: không bao giờ chặn webhook Telegram.
Payload chỉ gồm title/body ngắn/chat_id/url/tag — không token, không dữ liệu nhạy cảm thừa.
"""
from __future__ import annotations

import base64
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import has_permission, is_admin_staff
from app.models.push import PushSubscription
from app.models.staff import StaffUser

try:  # thư viện tùy chọn tại thời điểm import: thiếu thì push tự tắt
    from pywebpush import WebPushException, webpush
except ImportError:  # pragma: no cover
    webpush = None  # type: ignore[assignment]
    WebPushException = Exception  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="inbox-push")
PREVIEW_CHARS = 100


def enabled() -> bool:
    return bool(webpush and settings.vapid_public_key.strip() and settings.vapid_private_key.strip())


def public_key() -> Optional[str]:
    return settings.vapid_public_key.strip() if enabled() else None


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def generate_keys() -> dict[str, str]:
    """Cặp khóa VAPID (P-256): private = 32 byte base64url, public = điểm không nén base64url."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"public": _b64url(public), "private": _b64url(private)}


# ------------------------------------------------------------------ payload

def build_payload(*, chat_id: str, text: str, has_image: bool, sender_name: Optional[str], group_title: Optional[str]) -> dict[str, str]:
    body = (text or "").strip()
    if body.startswith("[Group ") and "] " in body:
        body = body.split("] ", 1)[1].strip()
    if body in ("[Ảnh]", "[photo]"):  # nhóm lưu văn bản giữ chỗ cho ảnh không có chú thích
        body = ""
    body = body or ("[Hình ảnh]" if has_image else "Tin nhắn mới")
    if len(body) > PREVIEW_CHARS:
        body = body[:PREVIEW_CHARS - 1].rstrip() + "…"
    who = sender_name or "Khách hàng"
    title = f"{who} · {group_title}" if group_title and chat_id.startswith("-") else who
    return {"title": title[:80], "body": body, "chat_id": chat_id,
            "url": f"/inbox?chat_id={quote(chat_id, safe='')}", "tag": f"inbox-{chat_id}"}


def payload_for_row(row: Any) -> dict[str, str]:
    has_image = bool(row.media_type and row.telegram_file_id)
    return build_payload(chat_id=str(row.chat_id), text=row.text or "", has_image=has_image,
                         sender_name=row.sender_display_name or row.username, group_title=row.group_title)


# ------------------------------------------------------------------ người nhận (RBAC)

def recipient_subscriptions(db: Session, chat_id: str) -> list[PushSubscription]:
    """Subscription active của user được phép thấy chat_id: Admin mọi chat; Staff chỉ trong phạm vi resolve_staff_scope."""
    from app.services.inbox import build_access

    subs = db.scalars(select(PushSubscription).where(PushSubscription.is_active.is_(True))).all()
    users: dict[int, Optional[StaffUser]] = {}
    allowed: dict[int, bool] = {}
    out: list[PushSubscription] = []
    for sub in subs:
        user = users.setdefault(sub.user_id, db.get(StaffUser, sub.user_id))
        if user is None or not user.is_active or int(user.token_version or 1) != int(sub.token_version or 1):
            sub.is_active = False  # phiên đã bị thu hồi
            sub.last_error = "Phiên/tài khoản đã bị thu hồi"
            continue
        if sub.user_id not in allowed:
            if is_admin_staff(user):
                allowed[sub.user_id] = True
            else:
                allowed[sub.user_id] = has_permission(user, "can_send_telegram")
        if not allowed[sub.user_id]:
            continue
        if not is_admin_staff(user):
            key = -sub.user_id - 1  # cache phạm vi theo user cho 1 lần gửi
            if key not in users:
                users[key] = build_access(db, user)  # type: ignore[assignment]
            if not users[key].allows(chat_id):  # type: ignore[union-attr]
                continue
        out.append(sub)
    return out


# ------------------------------------------------------------------ gửi

def _status_of(exc: Exception) -> Optional[int]:
    return getattr(getattr(exc, "response", None), "status_code", None)


def send_to(db: Session, subs: list[PushSubscription], payload: dict[str, str]) -> dict[str, int]:
    """Gửi tới từng subscription; 404/410 -> tắt subscription. Trả {sent, failed}."""
    result = {"sent": 0, "failed": 0}
    if not enabled():
        return result
    data = json.dumps(payload, ensure_ascii=False)
    claims = {"sub": settings.vapid_subject}
    for sub in subs:
        info = {"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}
        try:
            webpush(subscription_info=info, data=data, vapid_private_key=settings.vapid_private_key.strip(),
                    vapid_claims=dict(claims), ttl=3600, timeout=10)
            sub.last_success_at = datetime.now(timezone.utc)
            sub.last_error = None
            result["sent"] += 1
        except Exception as exc:  # noqa: BLE001 - lỗi push không được lan ra luồng chính
            status = _status_of(exc)
            result["failed"] += 1
            sub.last_error = f"{type(exc).__name__}{f' HTTP {status}' if status else ''}"[:200]
            if status in (404, 410):
                sub.is_active = False
    db.commit()
    return result


def _job(data: dict[str, Any]) -> None:
    from app import db as db_module

    try:
        with db_module.SessionLocal() as db:
            subs = recipient_subscriptions(db, data["chat_id"])
            if subs:
                send_to(db, subs, data["payload"])
            else:
                db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("Gửi Web Push thất bại", exc_info=True)


def _submit(fn: Any, *args: Any) -> None:
    _executor.submit(fn, *args)


def notify_inbound(row: Any) -> None:
    """Gọi sau khi tin INBOUND đã commit. Không chặn: trích dữ liệu thuần rồi giao cho thread riêng."""
    if not enabled() or row.direction != "INBOUND" or (row.sender_role or "").upper() in ("ADMIN", "STAFF"):
        return  # chỉ tin của khách; tin nhân sự trong nhóm không bắn
    _submit(_job, {"chat_id": str(row.chat_id), "payload": payload_for_row(row)})


if __name__ == "__main__":  # python -m app.services.push_notify generate
    if len(sys.argv) > 1 and sys.argv[1] == "generate":
        keys = generate_keys()
        print(f"ADSOS_VAPID_PUBLIC_KEY={keys['public']}\nADSOS_VAPID_PRIVATE_KEY={keys['private']}\nADSOS_VAPID_SUBJECT=mailto:admin@vextech.vn")
    else:
        print("Cách dùng: python -m app.services.push_notify generate")
