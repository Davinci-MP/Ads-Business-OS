from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base
from app.models.customer import utcnow
from app.models.types import UTCDateTime


class AccountCustomerLink(Base):
    """Additional customers; SyncedAdAccount.customer_id remains the primary."""

    __tablename__ = "account_customer_links"
    __table_args__ = (UniqueConstraint("account_id", "customer_id", name="uq_account_customer_link"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("synced_ad_accounts.id"), index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    customer = relationship("Customer")


class CampaignSpendBatch(Base):
    """A complete, verified, dated response. Empty responses also prove coverage."""

    __tablename__ = "campaign_spend_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("synced_ad_accounts.id"), index=True)
    date_start: Mapped[date] = mapped_column(Date)
    date_end: Mapped[date] = mapped_column(Date)
    data_status: Mapped[str] = mapped_column(String(16), default="VERIFIED", server_default="VERIFIED")
    error: Mapped[str | None] = mapped_column(String(512))
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class CampaignDailySpend(Base):
    __tablename__ = "campaign_daily_spend"
    __table_args__ = (UniqueConstraint("batch_id", "campaign_id", "business_date", name="uq_campaign_daily_batch"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("campaign_spend_batches.id"), index=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    business_date: Mapped[date] = mapped_column(Date)
    spend_amount: Mapped[Decimal] = mapped_column(Numeric(20, 2))
    currency: Mapped[str] = mapped_column(String(3))
