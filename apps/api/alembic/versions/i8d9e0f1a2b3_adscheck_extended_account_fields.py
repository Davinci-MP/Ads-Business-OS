"""Add extended Meta Ads Check fields to synced_ad_accounts."""

from alembic import op
import sqlalchemy as sa


revision = "i8d9e0f1a2b3"
down_revision = "h7c8d9e0f1a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("synced_ad_accounts", sa.Column("created_time_meta", sa.String(length=64), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("spend_today", sa.Float(), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("days_to_due", sa.Integer(), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("business_country_code", sa.String(length=16), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("disable_reason_code", sa.Integer(), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("owner_bm_id", sa.String(length=64), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("owner_bm_name", sa.String(length=255), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("linked_bm_id", sa.String(length=64), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("linked_bm_name", sa.String(length=255), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("timezone_offset_hours_utc", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("synced_ad_accounts", "timezone_offset_hours_utc")
    op.drop_column("synced_ad_accounts", "linked_bm_name")
    op.drop_column("synced_ad_accounts", "linked_bm_id")
    op.drop_column("synced_ad_accounts", "owner_bm_name")
    op.drop_column("synced_ad_accounts", "owner_bm_id")
    op.drop_column("synced_ad_accounts", "disable_reason_code")
    op.drop_column("synced_ad_accounts", "business_country_code")
    op.drop_column("synced_ad_accounts", "days_to_due")
    op.drop_column("synced_ad_accounts", "spend_today")
    op.drop_column("synced_ad_accounts", "created_time_meta")