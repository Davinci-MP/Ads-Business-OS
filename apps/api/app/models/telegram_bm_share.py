from datetime import datetime
from typing import Optional

from sqlalchemy import ForeignKey, JSON, String
from sqlalchemy.orm import Mapped, mapped_column
from app.models.base import Base
from app.models.customer import utcnow
from app.models.types import UTCDateTime


class TelegramBmShareProposal(Base):
    __tablename__ = "telegram_bm_share_proposals"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    group_chat_id: Mapped[str] = mapped_column(String(64))
    sender_id: Mapped[str] = mapped_column(String(64))
    email: Mapped[str] = mapped_column(String(254))
    payload: Mapped[dict] = mapped_column(JSON)
    notice_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(32), default="PENDING_ADMIN_APPROVAL", index=True)
    dedupe_key: Mapped[Optional[str]] = mapped_column(String(64), unique=True)
    nonce: Mapped[str] = mapped_column(String(32))
    admin_chat_id: Mapped[Optional[str]] = mapped_column(String(64))
    admin_message_id: Mapped[Optional[str]] = mapped_column(String(64))
    approved_by: Mapped[Optional[int]] = mapped_column(ForeignKey("staff_users.id"))
    approved_telegram_id: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    decided_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
