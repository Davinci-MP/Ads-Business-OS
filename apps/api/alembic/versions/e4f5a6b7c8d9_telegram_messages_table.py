"""Create telegram_messages table for 2-way customer Telegram inbox."""

from alembic import op
import sqlalchemy as sa


revision = "e4f5a6b7c8d9"
down_revision = "d3e4f5a6b7c8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telegram_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("chat_id", sa.String(length=64), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=True),
        sa.Column("direction", sa.String(length=16), nullable=False, server_default="INBOUND"),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_telegram_messages_chat_id", "telegram_messages", ["chat_id"])
    op.create_index("ix_telegram_messages_customer_id", "telegram_messages", ["customer_id"])
    op.create_index("ix_telegram_messages_direction", "telegram_messages", ["direction"])
    op.create_index("ix_telegram_messages_created_at", "telegram_messages", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_telegram_messages_created_at", table_name="telegram_messages")
    op.drop_index("ix_telegram_messages_direction", table_name="telegram_messages")
    op.drop_index("ix_telegram_messages_customer_id", table_name="telegram_messages")
    op.drop_index("ix_telegram_messages_chat_id", table_name="telegram_messages")
    op.drop_table("telegram_messages")
