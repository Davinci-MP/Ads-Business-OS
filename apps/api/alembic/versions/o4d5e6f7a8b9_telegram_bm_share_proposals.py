"""Durable customer-group BM share approval proposals."""
from alembic import op
import sqlalchemy as sa

revision = "o4d5e6f7a8b9"
down_revision = "n3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("telegram_bm_share_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("group_chat_id", sa.String(64), nullable=False),
        sa.Column("sender_id", sa.String(64), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("notice_ids", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("dedupe_key", sa.String(64), unique=True),
        sa.Column("nonce", sa.String(32), nullable=False),
        sa.Column("admin_chat_id", sa.String(64)), sa.Column("admin_message_id", sa.String(64)),
        sa.Column("approved_by", sa.Integer(), sa.ForeignKey("staff_users.id")),
        sa.Column("approved_telegram_id", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)))
    op.create_index("ix_telegram_bm_share_proposals_customer_id", "telegram_bm_share_proposals", ["customer_id"])
    op.create_index("ix_telegram_bm_share_proposals_status", "telegram_bm_share_proposals", ["status"])


def downgrade():
    op.drop_table("telegram_bm_share_proposals")
