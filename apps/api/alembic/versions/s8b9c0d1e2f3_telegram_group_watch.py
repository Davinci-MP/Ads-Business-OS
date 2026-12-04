"""telegram_group_members và snapshot hằng ngày

Revision ID: s8b9c0d1e2f3
Revises: r7a8b9c0d1e2
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa

revision = "s8b9c0d1e2f3"
down_revision = "r7a8b9c0d1e2"
branch_labels = None
depends_on = None


def _identity_columns():
    return [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("group_chat_id", sa.String(64), nullable=False),
        sa.Column("telegram_user_id", sa.String(32), nullable=False),
        sa.Column("username", sa.String(64), nullable=True),
        sa.Column("full_name", sa.String(255), nullable=False, server_default=""),
    ]


def upgrade() -> None:
    op.create_table(
        "telegram_group_members",
        *_identity_columns(),
        sa.Column("is_member", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("group_chat_id", "telegram_user_id", name="uq_tg_group_member"),
    )
    op.create_table(
        "telegram_group_member_snapshots",
        *_identity_columns(),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.UniqueConstraint("snapshot_date", "group_chat_id", "telegram_user_id", name="uq_tg_group_member_snapshot"),
    )
    for table in ("telegram_group_members", "telegram_group_member_snapshots"):
        for column in ("group_chat_id", "telegram_user_id"):
            op.create_index(f"ix_{table}_{column}", table, [column])
    op.create_index(
        "ix_telegram_group_member_snapshots_snapshot_date", "telegram_group_member_snapshots", ["snapshot_date"]
    )


def downgrade() -> None:
    op.drop_table("telegram_group_member_snapshots")
    op.drop_table("telegram_group_members")
