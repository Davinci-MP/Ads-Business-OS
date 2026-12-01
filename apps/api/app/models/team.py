"""Models cho Đa Công ty / Đa Team, gán Nhân viên theo Team và đồng bộ Link Sheet Team."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Numeric, String, Text, UniqueConstraint, false, true
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.types import UTCDateTime


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Team(Base):
    """Đơn vị Công ty / Team quản lý nhóm khách hàng và bảng Google Sheet tổng của Team."""

    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    company_name: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    sheet_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    spreadsheet_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    last_sheet_sync_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    group_chat_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    partner_leader_ids_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true(), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False)


class StaffTeamAssignment(Base):
    """Phân công nhân viên theo Team (hỗ trợ bật 'Quản lý toàn bộ Team' + % hoa hồng mặc định của Team)."""

    __tablename__ = "staff_team_assignments"
    __table_args__ = (
        UniqueConstraint("staff_id", "team_id", name="uq_staff_team_assignment"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staff_members.id", ondelete="CASCADE"), nullable=False, index=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True)
    manage_full_team: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    commission_basis: Mapped[str] = mapped_column(String(32), default="ON_SERVICE_FEE", nullable=False)
    commission_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=Decimal("0.0000"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False)
