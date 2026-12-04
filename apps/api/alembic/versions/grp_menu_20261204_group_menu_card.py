"""pending bot menu card per group

Revision ID: grp_menu_20261204
Revises: grp_20261204
"""
from alembic import op
import sqlalchemy as sa

revision = "grp_menu_20261204"
down_revision = "grp_20261204"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("telegram_groups", sa.Column("menu_message_id", sa.Integer(), nullable=True))
    op.add_column("telegram_groups", sa.Column("menu_sent_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("telegram_groups", "menu_sent_at")
    op.drop_column("telegram_groups", "menu_message_id")
