"""Models cho hệ thống giám sát realtime: thói quen set ads & log cảnh báo chống spam."""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Integer, JSON, String, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.types import UTCDateTime


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CustomerAdHabitProfile(Base):
    __tablename__ = "customer_ad_habit_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), unique=True, index=True)
    usual_hours_json: Mapped[list] = mapped_column(JSON, default=list)
    known_name_tokens_json: Mapped[list] = mapped_column(JSON, default=list)
    sample_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    baseline_initialized: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class RealtimeAlertLog(Base):
    __tablename__ = "realtime_alert_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    alert_type: Mapped[str] = mapped_column(String(32), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id"), index=True)
    meta_campaign_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    ad_account_meta_id: Mapped[Optional[str]] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(32), default="NORMAL")
    detail_json: Mapped[Optional[dict]] = mapped_column(JSON)
    resolved_status: Mapped[Optional[str]] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
