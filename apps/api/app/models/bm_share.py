from datetime import datetime
from typing import Optional

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.models.base import Base
from app.models.customer import utcnow
from app.models.types import UTCDateTime


class BmShareRequest(Base):
    __tablename__ = "bm_share_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    ad_account_id: Mapped[int] = mapped_column(ForeignKey("ad_accounts.id"), index=True)
    via_id: Mapped[int] = mapped_column(ForeignKey("via_profiles.id"))
    business_id: Mapped[str] = mapped_column(String(64))
    share_mode: Mapped[str] = mapped_column(String(16))
    target_value: Mapped[str] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(32), default="EMPLOYEE")
    tasks: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["ADVERTISE", "ANALYZE"])
    business_user_id: Mapped[Optional[str]] = mapped_column(String(64))
    invite_link: Mapped[Optional[str]] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="PENDING_ACCEPT", index=True)
    error_code: Mapped[Optional[str]] = mapped_column(String(64))
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[int] = mapped_column(ForeignKey("staff_users.id"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    active_key: Mapped[Optional[str]] = mapped_column(String(64), unique=True)
    processing_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())
    phase: Mapped[str] = mapped_column(String(32), default="NEW")
    assignment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("ad_account_assignments.id"))
    assignment_created: Mapped[bool] = mapped_column(Boolean, default=False)
    pending_outbox_id: Mapped[Optional[int]] = mapped_column(ForeignKey("telegram_outbox.id"))
    assigned_outbox_id: Mapped[Optional[int]] = mapped_column(ForeignKey("telegram_outbox.id"))
