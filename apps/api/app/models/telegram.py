"""Database models cho Telegram Bot Configuration, Automation Rules và Activity Logs."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Index, Numeric, String, Text, UniqueConstraint, false, true
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.customer import utcnow
from app.models.types import UTCDateTime


class TelegramBotConfig(Base):
    """Cấu hình động cho Telegram Bot Agent (hỗ trợ lưu và quản lý qua UI Dashboard)."""

    __tablename__ = "telegram_bot_configs"

    id: Mapped[int] = mapped_column(primary_key=True)
    encrypted_bot_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    encrypted_webhook_secret: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    admin_chat_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    allowed_chat_ids: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    staff_customer_scope: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    webhook_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class AutomationRule(Base):
    """Quy tắc tự động hoá (tự động tắt campaign khi vượt ngân sách, cảnh báo thẻ VCC, báo cáo định kỳ)."""

    __tablename__ = "automation_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    rule_type: Mapped[str] = mapped_column(String(64))  # AUTO_PAUSE_SPEND_LIMIT, ALERT_LOW_VCC_BALANCE, DAILY_REPORT_SCHEDULE, ALERT_HIGH_DRIFT_SPEND
    threshold: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(16), default="VND")
    target_entity_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    action_type: Mapped[str] = mapped_column(String(64), default="TELEGRAM_ALERT")
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_triggered_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    trigger_count: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class TelegramActivityLog(Base):
    """Nhật ký lệnh và phản hồi của Telegram Bot Agent."""

    __tablename__ = "telegram_activity_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    update_id: Mapped[Optional[str]] = mapped_column(String(64), unique=True, index=True, nullable=True)
    chat_id: Mapped[str] = mapped_column(String(64), index=True)
    username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    command: Mapped[str] = mapped_column(String(255))
    response_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="SUCCESS")  # SUCCESS, REJECTED, ERROR
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class TelegramMessage(Base):
    """Hộp thư lưu tin nhắn văn bản 2 chiều giữa Khách hàng và Telegram Bot."""

    __tablename__ = "telegram_messages"
    __table_args__ = (
        Index("uq_telegram_message_identity", "chat_id", "telegram_message_id", unique=True),
        Index("ix_telegram_group_history", "chat_id", "sent_at", "id"),
        Index("ix_telegram_messages_unread", "direction", "is_read", "chat_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(64), index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    direction: Mapped[str] = mapped_column(String(16), default="INBOUND", index=True)  # INBOUND / OUTBOUND
    text: Mapped[str] = mapped_column(Text)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    sender_telegram_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    sender_display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    sender_role: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    telegram_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    sent_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    edited_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    group_title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    sender_username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Media nhóm: chỉ lưu file_id của Telegram; byte ảnh chỉ tải theo yêu cầu qua backend (không lộ BOT_TOKEN).
    media_type: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    telegram_file_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    media_mime: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    # Hàng đợi bóc bill nền: QUEUED -> DONE | SKIPPED | ERROR (NULL: không cần quét).
    bill_scan_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, index=True)
    bill_scan_attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    # Tin được reply (D-101): ngữ cảnh để AI suy luận khách khi Trưởng phòng chuyển thay nhân viên.
    reply_to_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    reply_to_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reply_to_sender_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    reply_to_sender_telegram_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    # Live Chat Web CRM (D-102). sent_by_user_id: nhân sự gửi tin OUTBOUND; status SENT|FAILED (NULL cũ coi là SENT).
    sent_by_user_id: Mapped[Optional[int]] = mapped_column(nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(8), default="SENT", server_default="SENT")
    send_error: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    read_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    read_by_user_id: Mapped[Optional[int]] = mapped_column(nullable=True)


class TopupSubmission(Base):
    """Lưu yêu cầu duyệt bill chuyển khoản / TXID TRC20 từ Leader Team đối tác trong Group."""

    __tablename__ = "topup_submissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[Optional[int]] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"), nullable=True, index=True)
    customer_id: Mapped[Optional[int]] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True)
    group_chat_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    sender_user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    sender_username: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    caption: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    telegram_file_id: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    txid: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False, index=True)
    reviewed_by: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)
    # Bill AI bóc từ nhóm (D-099). source: LEADER (luồng cũ) | AI_GROUP. Không bao giờ tự cộng số dư.
    source: Mapped[str] = mapped_column(String(16), default="LEADER", server_default="LEADER")
    telegram_message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(20, 6), nullable=True)  # số đề xuất, Admin có thể sửa
    currency: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    ai_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(20, 6), nullable=True)  # đúng số AI đọc, bất biến
    ai_currency: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    bank_or_wallet: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    transaction_ref: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    transfer_content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ai_confidence: Mapped[Optional[Decimal]] = mapped_column(Numeric(5, 4), nullable=True)
    ai_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    duplicate_warning: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    ledger_transaction_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    # D-101: gợi ý khách của AI. KHÔNG phải customer_id: không tự khóa khách, Admin quyết khi Duyệt.
    suggested_customer_id: Mapped[Optional[int]] = mapped_column(nullable=True, index=True)
    suggested_confidence: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)  # high | medium | low
    match_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sender_display_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # D-112: tỉ giá USDT→VND do Admin nhập khi Duyệt và trạng thái ghi dòng lên Sheet khách xem.
    exchange_rate: Mapped[Optional[Decimal]] = mapped_column(Numeric(20, 6), nullable=True)
    converted_vnd_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(20, 6), nullable=True)
    sheet_sync_status: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # SYNCED | FAILED | SKIPPED
    sheet_tab_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    sheet_row: Mapped[Optional[int]] = mapped_column(nullable=True)
    sheet_synced_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    sheet_sync_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("uq_topup_group_message", "group_chat_id", "telegram_message_id", unique=True),
    )


class TelegramGroupMember(Base):
    """Thành viên bot đã thấy trong nhóm công ty đang theo dõi."""

    __tablename__ = "telegram_group_members"
    __table_args__ = (UniqueConstraint("group_chat_id", "telegram_user_id", name="uq_tg_group_member"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    group_chat_id: Mapped[str] = mapped_column(String(64), index=True)
    telegram_user_id: Mapped[str] = mapped_column(String(32), index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    full_name: Mapped[str] = mapped_column(String(255), default="")
    is_member: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    last_reminded_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    reminder_message_id: Mapped[Optional[int]] = mapped_column(nullable=True)  # tin trong nhóm chờ tự xoá


class TelegramPendingDeletion(Base):
    """Tin nhắn CHÍNH BOT đã gửi trong nhóm, chờ tự xoá sau delete_at.

    Bền vững trong DB nên job định kỳ vẫn xoá chắc chắn kể cả khi tiến trình Railway restart
    (không phụ thuộc task in-memory). Chỉ lưu message_id do bot gửi -> không bao giờ đụng tin của người dùng.
    telegram_user_id: ai được nhắc, để khi họ đồng bộ xong ở chat riêng thì xoá ngay tin nhắc của họ.
    """

    __tablename__ = "telegram_pending_deletions"
    __table_args__ = (UniqueConstraint("chat_id", "message_id", name="uq_tg_pending_delete"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(64), index=True)
    message_id: Mapped[int] = mapped_column()
    telegram_user_id: Mapped[Optional[str]] = mapped_column(String(32), index=True, nullable=True)
    reason: Mapped[str] = mapped_column(String(32), default="sync_reminder")
    delete_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class TelegramGroup(Base):
    """Nhóm bot đã được thêm vào (tên, trạng thái); liên kết khách nằm ở Customer.group_chat_id."""

    __tablename__ = "telegram_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    group_chat_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    is_ignored: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    menu_message_id: Mapped[Optional[int]] = mapped_column(nullable=True)  # thẻ menu của bot chờ tự xoá
    menu_sent_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime(), nullable=True)
    added_by_user_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)  # NULL: chưa ghi nhận
    added_by_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    card_message_id: Mapped[Optional[int]] = mapped_column(nullable=True)  # thẻ duyệt mới nhất ở chat Admin
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, onupdate=utcnow)


class TelegramGroupMemberSnapshot(Base):
    __tablename__ = "telegram_group_member_snapshots"
    __table_args__ = (
        UniqueConstraint("snapshot_date", "group_chat_id", "telegram_user_id", name="uq_tg_group_member_snapshot"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_date: Mapped[date] = mapped_column(Date, index=True)
    group_chat_id: Mapped[str] = mapped_column(String(64), index=True)
    telegram_user_id: Mapped[str] = mapped_column(String(32), index=True)
    username: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    full_name: Mapped[str] = mapped_column(String(255), default="")
