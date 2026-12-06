"""telegram pending deletions (tự xoá tin nhắc đồng bộ trong nhóm)

Revision ID: v2a3b4c5d6e7
Revises: grp_admin_20261204
"""
from alembic import op
import sqlalchemy as sa

revision = "v2a3b4c5d6e7"
down_revision = "grp_admin_20261204"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_pending_deletions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("chat_id", sa.String(length=64), nullable=False),
        sa.Column("message_id", sa.Integer(), nullable=False),
        sa.Column("telegram_user_id", sa.String(length=32), nullable=True),
        sa.Column("reason", sa.String(length=32), nullable=False, server_default="sync_reminder"),
        sa.Column("delete_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chat_id", "message_id", name="uq_tg_pending_delete"),
    )
    op.create_index(
        "ix_telegram_pending_deletions_chat_id", "telegram_pending_deletions", ["chat_id"]
    )
    op.create_index(
        "ix_telegram_pending_deletions_telegram_user_id",
        "telegram_pending_deletions",
        ["telegram_user_id"],
    )
    op.create_index(
        "ix_telegram_pending_deletions_delete_at", "telegram_pending_deletions", ["delete_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_telegram_pending_deletions_delete_at", table_name="telegram_pending_deletions")
    op.drop_index(
        "ix_telegram_pending_deletions_telegram_user_id", table_name="telegram_pending_deletions"
    )
    op.drop_index("ix_telegram_pending_deletions_chat_id", table_name="telegram_pending_deletions")
    op.drop_table("telegram_pending_deletions")
