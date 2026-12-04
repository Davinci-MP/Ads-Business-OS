"""telegram groups known to the bot

Revision ID: grp_20261204
Revises: t9c0d1e2f3a4
"""
from alembic import op
import sqlalchemy as sa

revision = "grp_20261204"
down_revision = "t9c0d1e2f3a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("group_chat_id", sa.String(64), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_ignored", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_telegram_groups_group_chat_id", "telegram_groups", ["group_chat_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_telegram_groups_group_chat_id", table_name="telegram_groups")
    op.drop_table("telegram_groups")
