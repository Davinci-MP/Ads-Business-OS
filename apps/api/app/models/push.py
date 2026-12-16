"""Web Push subscription theo thiết bị (D-106). Thu hồi tự động khi user bị khóa/đổi mật khẩu/thu hồi phiên."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, event, inspect, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.models.base import Base
from app.models.customer import utcnow
from app.models.staff import StaffUser
from app.models.types import UTCDateTime


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("staff_users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(Text)
    auth: Mapped[str] = mapped_column(Text)
    user_agent: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # token_version của user lúc đăng ký: lưới an toàn nếu phiên bị thu hồi mà không qua hook (vd SQL trực tiếp).
    token_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


@event.listens_for(Session, "before_flush")
def _revoke_push_on_account_change(session: Session, _ctx, _instances) -> None:
    """User bị vô hiệu hóa / đổi mật khẩu / thu hồi phiên (token_version đổi) -> tắt mọi subscription của họ."""
    for obj in list(session.dirty):
        if not isinstance(obj, StaffUser) or obj.id is None:
            continue
        state = inspect(obj)
        version = state.attrs.token_version.history
        active = state.attrs.is_active.history
        deactivated = active.has_changes() and obj.is_active is False
        if version.has_changes() or deactivated:
            with session.no_autoflush:
                session.execute(update(PushSubscription).where(
                    PushSubscription.user_id == obj.id, PushSubscription.is_active.is_(True)).values(
                    is_active=False, last_error="Phiên/tài khoản đã bị thu hồi"))
