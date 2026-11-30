"""Create customer_ad_habit_profiles and realtime_alert_logs tables."""

from alembic import op
import sqlalchemy as sa


revision = "d3e4f5a6b7c8"
down_revision = "c2d3e4f5a6b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_ad_habit_profiles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("usual_hours_json", sa.JSON(), nullable=False),
        sa.Column("known_name_tokens_json", sa.JSON(), nullable=False),
        sa.Column("sample_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("baseline_initialized", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("customer_id", name="uq_customer_ad_habit_profile_customer"),
    )
    op.create_index(
        "ix_customer_ad_habit_profiles_customer_id",
        "customer_ad_habit_profiles",
        ["customer_id"],
    )

    op.create_table(
        "realtime_alert_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("alert_type", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=True),
        sa.Column("meta_campaign_id", sa.String(length=64), nullable=True),
        sa.Column("ad_account_meta_id", sa.String(length=64), nullable=True),
        sa.Column("severity", sa.String(length=32), nullable=False, server_default="NORMAL"),
        sa.Column("detail_json", sa.JSON(), nullable=True),
        sa.Column("resolved_status", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_realtime_alert_logs_idempotency_key"),
    )
    op.create_index("ix_realtime_alert_logs_alert_type", "realtime_alert_logs", ["alert_type"])
    op.create_index("ix_realtime_alert_logs_idempotency_key", "realtime_alert_logs", ["idempotency_key"])
    op.create_index("ix_realtime_alert_logs_customer_id", "realtime_alert_logs", ["customer_id"])
    op.create_index("ix_realtime_alert_logs_meta_campaign_id", "realtime_alert_logs", ["meta_campaign_id"])


def downgrade() -> None:
    op.drop_index("ix_realtime_alert_logs_meta_campaign_id", table_name="realtime_alert_logs")
    op.drop_index("ix_realtime_alert_logs_customer_id", table_name="realtime_alert_logs")
    op.drop_index("ix_realtime_alert_logs_idempotency_key", table_name="realtime_alert_logs")
    op.drop_index("ix_realtime_alert_logs_alert_type", table_name="realtime_alert_logs")
    op.drop_table("realtime_alert_logs")

    op.drop_index("ix_customer_ad_habit_profiles_customer_id", table_name="customer_ad_habit_profiles")
    op.drop_table("customer_ad_habit_profiles")
