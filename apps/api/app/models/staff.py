import hashlib
import os
import secrets
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base
from .customer import utcnow
from .types import UTCDateTime


# Mật khẩu mặc định từng được seed cho tài khoản admin: dùng để cảnh báo và để CHẶN đặt lại đúng giá trị này.
KNOWN_DEFAULT_ADMIN_PASSWORD = "Admin@123"


def hash_password(password: str) -> str:
    """Hash password using PBKDF2-SHA256 with 256k iterations + salt."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 256000
    )
    return f"{salt}:{dk.hex()}"


_hash_password = hash_password


def verify_password(stored: str, candidate: str) -> bool:
    """Verify a candidate password against a stored hash 'salt:hexdigest'."""
    try:
        stored_salt, stored_hash = stored.split(":", 1)
        dk = hashlib.pbkdf2_hmac(
            "sha256", candidate.encode("utf-8"), stored_salt.encode("utf-8"), 256000
        )
        return dk.hex() == stored_hash
    except Exception:
        return False


class StaffUser(Base):
    __tablename__ = "staff_users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(120), unique=True, nullable=False, index=True)
    full_name = Column(String(200), nullable=True)
    email = Column(String(200), nullable=True)
    password_hash = Column(String(256), nullable=False)
    role = Column(
        String(30),
        nullable=False,
        default="STAFF_SUPPORT",
        comment="OWNER | STAFF_OPS | STAFF_SUPPORT | ACCOUNTANT",
    )
    is_active = Column(Boolean, nullable=False, default=True)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    assigned_customer_ids = Column(
        JSON,
        nullable=True,
        default=None,
        comment="List of customer IDs assigned to STAFF_SUPPORT",
    )
    token_version = Column(Integer, nullable=False, default=1, server_default="1")
    company_id = Column(Integer, nullable=True)
    team_ids = Column(JSON, nullable=True, default=None)
    permissions = Column(JSON, nullable=True, default=None)

    # Relationships
    audit_logs = relationship(
        "StaffAuditLog", back_populates="staff", cascade="all, delete-orphan"
    )


class StaffAuditLog(Base):
    __tablename__ = "staff_audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    staff_id = Column(
        Integer, ForeignKey("staff_users.id", ondelete="SET NULL"), nullable=True
    )
    username = Column(String(120), nullable=True)
    role = Column(String(30), nullable=True)
    action_type = Column(
        String(50),
        nullable=False,
        comment="LOGIN | SHARE_BM | ASSIGN_TKQC | SHARE_PIXEL | REMOVE_ADMIN | UPDATE_ACCOUNT | STAFF_CRUD",
    )
    target_bm_id = Column(String(50), nullable=True)
    target_account_ids = Column(
        JSON, nullable=True, comment="JSON list of account IDs affected"
    )
    recipient_info = Column(String(255), nullable=True)
    # S: SUCCESS, F: FAILED, B: BLOCKED
    status = Column(String(10), nullable=False, default="SUCCESS")
    detail = Column(Text, nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    staff = relationship("StaffUser", back_populates="audit_logs")


class StaffMember(Base):
    """Hồ sơ nhân viên CRM (lương cứng, ngày vào làm, Telegram, liên kết tài khoản đăng nhập)."""

    __tablename__ = "staff_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    phone: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    telegram_chat_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    telegram_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    role_title: Mapped[str] = mapped_column(String(64), nullable=False, default="CSKH")
    joined_at: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    base_salary: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False, default=Decimal("0.00"))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="ACTIVE")
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("staff_users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False)


class StaffCustomerAssignment(Base):
    """Phân công khách hàng cho nhân viên kèm nguồn khách và tỷ lệ chia sẻ hoa hồng."""

    __tablename__ = "staff_customer_assignments"
    __table_args__ = (
        UniqueConstraint("staff_id", "customer_id", name="uq_staff_customer_assignment"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    staff_id: Mapped[int] = mapped_column(ForeignKey("staff_members.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    acquisition_type: Mapped[str] = mapped_column(String(32), nullable=False, default="COMPANY_ASSIGNED")
    commission_basis: Mapped[str] = mapped_column(String(32), nullable=False, default="ON_SERVICE_FEE")
    commission_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False, default=Decimal("0.0000"))
    effective_from: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False)
