"""Sender context, original timestamps and retry identity for Telegram history."""
from alembic import op
import sqlalchemy as sa

revision = "y5d6e7f8a9b0"
down_revision = "x4c5d6e7f8a9"
branch_labels = None
depends_on = None


def upgrade():
    for column in (
        sa.Column("sender_telegram_id", sa.String(32), nullable=True),
        sa.Column("sender_display_name", sa.String(255), nullable=True),
        sa.Column("sender_role", sa.String(16), nullable=True),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("edited_at", sa.DateTime(), nullable=True),
    ):
        op.add_column("telegram_messages", column)
    op.create_index("uq_telegram_message_identity", "telegram_messages", ["chat_id", "telegram_message_id"], unique=True)
    op.create_index("ix_telegram_group_history", "telegram_messages", ["chat_id", "sent_at", "id"])


def downgrade():
    op.drop_index("ix_telegram_group_history", table_name="telegram_messages")
    op.drop_index("uq_telegram_message_identity", table_name="telegram_messages")
    for name in ("edited_at", "sent_at", "telegram_message_id", "sender_role", "sender_display_name", "sender_telegram_id"):
        op.drop_column("telegram_messages", name)
