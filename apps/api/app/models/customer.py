from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import Boolean, Date, ForeignKey, JSON, Numeric, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.types import UTCDateTime

RECON_SIMPLE_FEE = "SIMPLE_FEE"
RECON_PROFIT_SHARE = "PROFIT_SHARE"

DEFAULT_FEE_RATE = Decimal("0.04")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    telegram_chat_id: Mapped[Optional[str]] = mapped_column(String(64))
    telegram_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    extra_telegram_contacts_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    group_chat_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    allow_bot_inbox: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    fee_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), default=DEFAULT_FEE_RATE)
    recon_mode: Mapped[str] = mapped_column(String(32), default=RECON_SIMPLE_FEE)
    profit_share_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sheet_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    sheet_tab_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    internal_sheet_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    internal_sheet_tab_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    team_id: Mapped[Optional[int]] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True)
    public_sheet_url: Mapped[Optional[str]] = mapped_column(String(1024), nullable=True)
    public_sheet_url_source: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    public_sheet_url_locked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    sync_time: Mapped[Optional[str]] = mapped_column(String(5), nullable=True, index=True)
    budget_alert_threshold_vnd: Mapped[Optional[Decimal]] = mapped_column(Numeric(18, 2))
    daily_report_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())  # D-131: tạm ngưng báo cáo ngày
    internal_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # D-107: ghi chú nội bộ cho /inbox, không gửi Telegram
    portal_token: Mapped[Optional[str]] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class CustomerSheetSyncRun(Base):
    __tablename__ = "customer_sheet_sync_runs"
    __table_args__ = (
        UniqueConstraint("customer_id", "scheduled_for", name="uq_customer_sheet_sync_run"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    scheduled_for: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    report_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(32), default="CREATED", index=True)
    rows_json: Mapped[Optional[list]] = mapped_column(JSON)
    backup_json: Mapped[Optional[list]] = mapped_column(JSON)
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    executed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime())


def parse_extra_telegram_contacts(raw: object) -> list[dict[str, str]]:
    """Chuẩn hóa danh sách liên hệ Telegram phụ [{chat_id, username}] (bỏ @, loại trùng)."""
    import json

    items: list[dict[str, str]] = []
    if raw is None:
        return items
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return items
        try:
            raw = json.loads(stripped)
        except Exception:
            return items
    if not isinstance(raw, list):
        return items
    seen: set[tuple[str, str]] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("chat_id") or "").strip()
        uname = str(entry.get("username") or "").strip().lstrip("@")
        if not cid and not uname:
            continue
        key = (cid, uname.lower())
        if key in seen:
            continue
        seen.add(key)
        items.append({"chat_id": cid, "username": uname})
    return items


def serialize_extra_telegram_contacts(raw: object) -> Optional[str]:
    import json

    items = parse_extra_telegram_contacts(raw)
    return json.dumps(items) if items else None


def get_customer_telegram_contacts(customer: Customer) -> list[dict[str, str]]:
    """Hợp nhất liên hệ Telegram chính + phụ của 1 Customer, chuẩn hóa bỏ @ và loại trùng."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(cid_raw: object, uname_raw: object) -> None:
        cid = str(cid_raw or "").strip()
        uname = str(uname_raw or "").strip().lstrip("@")
        if not cid and not uname:
            return
        key = (cid, uname.lower())
        if key in seen:
            return
        seen.add(key)
        out.append({"chat_id": cid, "username": uname})

    _add(customer.telegram_chat_id, customer.telegram_username)
    for extra in parse_extra_telegram_contacts(getattr(customer, "extra_telegram_contacts_json", None)):
        _add(extra.get("chat_id"), extra.get("username"))
    return out


def customer_has_telegram_link(customer: Customer) -> bool:
    """True nếu khách ĐÃ liên kết Telegram: có ÍT NHẤT MỘT chat_id (chính hoặc liên hệ phụ).

    Telegram không giả mạo được chat_id và bot chỉ nhắn/nhận diện được khi có chat_id (xem D-080),
    nên liên hệ phụ chỉ có @username (thiếu chat_id) KHÔNG được tính là đã liên kết.
    """
    return any(contact["chat_id"] for contact in get_customer_telegram_contacts(customer))
