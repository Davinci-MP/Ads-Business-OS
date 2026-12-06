"""Shared account membership and dated campaign spend (D-093)."""
from alembic import op
import sqlalchemy as sa

revision = "x4c5d6e7f8a9"
down_revision = "w3b4c5d6e7f8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("campaigns", sa.Column("customer_assignment_source", sa.String(16), nullable=True))
    op.create_table("account_customer_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("synced_ad_accounts.id"), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("account_id", "customer_id", name="uq_account_customer_link"))
    op.create_index("ix_account_customer_links_account_id", "account_customer_links", ["account_id"])
    op.create_index("ix_account_customer_links_customer_id", "account_customer_links", ["customer_id"])
    op.create_table("campaign_spend_batches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("synced_ad_accounts.id"), nullable=False),
        sa.Column("date_start", sa.Date(), nullable=False),
        sa.Column("date_end", sa.Date(), nullable=False),
        sa.Column("data_status", sa.String(16), nullable=False, server_default="VERIFIED"),
        sa.Column("error", sa.String(512), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_campaign_spend_batches_account_id", "campaign_spend_batches", ["account_id"])
    op.create_table("campaign_daily_spend",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("campaign_spend_batches.id"), nullable=False),
        sa.Column("campaign_id", sa.Integer(), sa.ForeignKey("campaigns.id"), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("spend_amount", sa.Numeric(20, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.UniqueConstraint("batch_id", "campaign_id", "business_date", name="uq_campaign_daily_batch"))
    op.create_index("ix_campaign_daily_spend_batch_id", "campaign_daily_spend", ["batch_id"])
    op.create_index("ix_campaign_daily_spend_campaign_id", "campaign_daily_spend", ["campaign_id"])


def downgrade():
    op.drop_table("campaign_daily_spend")
    op.drop_table("campaign_spend_batches")
    op.drop_table("account_customer_links")
    op.drop_column("campaigns", "customer_assignment_source")
