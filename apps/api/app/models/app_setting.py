"""Kho cấu hình tích hợp do OWNER nhập trên web (giá trị luôn mã hóa Fernet)."""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import Optional

from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.customer import utcnow
from app.models.types import UTCDateTime


def hashed_setting_key(prefix: str, value: str) -> str:
    if len(prefix) > 32:
        raise ValueError("Prefix cấu hình quá dài để giữ hash an toàn trong key 64 ký tự.")
    return prefix + sha256(value.encode("utf-8")).hexdigest()[:64 - len(prefix)]


class AppSetting(Base):
    """Một cấu hình tích hợp hoặc điều khiển tích hợp đã định danh trong app_settings."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    encrypted_value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)
