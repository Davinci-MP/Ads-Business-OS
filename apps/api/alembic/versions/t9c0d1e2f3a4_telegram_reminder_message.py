"""telegram group reminder message id

Revision ID: t9c0d1e2f3a4
Revises: s8b9c0d1e2f3
"""
from alembic import op
import sqlalchemy as sa

revision = "t9c0d1e2f3a4"
down_revision = "s8b9c0d1e2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("telegram_group_members", sa.Column("reminder_message_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("telegram_group_members", "reminder_message_id")
