"""who added the bot and the admin approval card per group

Revision ID: grp_admin_20261204
Revises: grp_menu_20261204
"""
from alembic import op
import sqlalchemy as sa

revision = "grp_admin_20261204"
down_revision = "grp_menu_20261204"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("telegram_groups", sa.Column("added_by_user_id", sa.String(length=32), nullable=True))
    op.add_column("telegram_groups", sa.Column("added_by_name", sa.String(length=255), nullable=True))
    op.add_column("telegram_groups", sa.Column("card_message_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("telegram_groups", "card_message_id")
    op.drop_column("telegram_groups", "added_by_name")
    op.drop_column("telegram_groups", "added_by_user_id")
