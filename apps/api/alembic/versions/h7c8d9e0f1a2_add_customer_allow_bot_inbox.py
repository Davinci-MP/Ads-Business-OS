"""Add allow_bot_inbox column to customers table."""

from alembic import op
import sqlalchemy as sa


revision = "h7c8d9e0f1a2"
down_revision = "g6b7c8d9e0f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "customers",
        sa.Column("allow_bot_inbox", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("customers", "allow_bot_inbox")
