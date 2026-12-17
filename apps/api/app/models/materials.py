"""D-113: Kho & bán nguyên liệu (VIA / TKQC / Page). Bảng prefix `material_`, tách khỏi `customers`.

Khách mua lẻ bên ngoài nằm ở `material_buyers`, KHÔNG ở `customers`. Mỗi dòng giao dịch có `customer_id` (khách CRM)
HOẶC `buyer_id` (khách lẻ). Secret VIA luôn lưu dạng mã hóa Fernet (`*_enc`).
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, Date, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.customer import utcnow
from app.models.types import UTCDateTime


class _Stamped:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class MaterialBuyer(_Stamped, Base):
    __tablename__ = "material_buyers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    name_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)  # casefold, duy nhất
    contact: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    linked_customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)


class MaterialVia(_Stamped, Base):
    __tablename__ = "material_vias"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fb_uid: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(8), default="LIVE", index=True)  # LIVE | DIE
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    buyer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_buyers.id", ondelete="SET NULL"), nullable=True, index=True)
    fb_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    two_fa_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    email_password_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    backup_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    cookie_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    token_enc: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_sheet_row: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)


class MaterialAdAccountAssignment(_Stamped, Base):
    __tablename__ = "material_ad_account_assignments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assigned_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    via_fb_uid: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    via_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_vias.id", ondelete="SET NULL"), nullable=True, index=True)
    ad_account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # không tiền tố act_
    account_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    buyer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_buyers.id", ondelete="SET NULL"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(8), default="LIVE")  # LIVE | DIE (lúc cấp)
    flag_note: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    source_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True)  # import idempotent


class MaterialSale(_Stamped, Base):
    __tablename__ = "material_sales"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_material_sales_qty_pos"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sale_date: Mapped[date] = mapped_column(Date, nullable=False)
    month_key: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    buyer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_buyers.id", ondelete="SET NULL"), nullable=True, index=True)
    item_type: Mapped[str] = mapped_column(String(8), nullable=False)  # TKQC | VIA | PAGE | OTHER
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_usd: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    total_usd: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    payment_status: Mapped[str] = mapped_column(String(8), default="UNPAID", index=True)  # PAID | UNPAID
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    source_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True)  # import idempotent


class MaterialPurchase(_Stamped, Base):
    __tablename__ = "material_purchases"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_material_purchases_qty_pos"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purchase_date: Mapped[date] = mapped_column(Date, nullable=False)
    month_key: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    item_category: Mapped[str] = mapped_column(String(64), nullable=False)
    unit_price_vnd: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    total_vnd: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    payment_status: Mapped[str] = mapped_column(String(8), default="PAID")
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    source_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True)  # import idempotent


class MaterialFundEntry(_Stamped, Base):
    __tablename__ = "material_fund_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    month_key: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    amount_vnd: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)
    status: Mapped[str] = mapped_column(String(8), default="DONE")  # DONE | PENDING
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    source_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True)  # import idempotent


class MaterialSetting(Base):
    __tablename__ = "material_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
    updated_by: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)
