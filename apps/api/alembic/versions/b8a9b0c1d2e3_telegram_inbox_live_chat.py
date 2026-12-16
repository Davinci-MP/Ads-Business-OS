"""Live chat Web CRM: outbound sender, delivery status and read audit on telegram_messages (D-102)."""
from alembic import op
import sqlalchemy as sa

revision = "b8a9b0c1d2e3"
down_revision = "a7f8a9b0c1d2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("telegram_messages", sa.Column("sent_by_user_id", sa.Integer(), nullable=True))
    op.add_column("telegram_messages", sa.Column("status", sa.String(8), nullable=False, server_default="SENT"))
    op.add_column("telegram_messages", sa.Column("send_error", sa.String(255), nullable=True))
    op.add_column("telegram_messages", sa.Column("read_at", sa.DateTime(), nullable=True))
    op.add_column("telegram_messages", sa.Column("read_by_user_id", sa.Integer(), nullable=True))
    op.create_index("ix_telegram_messages_sent_by_user_id", "telegram_messages", ["sent_by_user_id"])
    op.create_index("ix_telegram_messages_unread", "telegram_messages", ["direction", "is_read", "chat_id"])


def downgrade():
    op.drop_index("ix_telegram_messages_unread", table_name="telegram_messages")
    op.drop_index("ix_telegram_messages_sent_by_user_id", table_name="telegram_messages")
    for name in ("read_by_user_id", "read_at", "send_error", "status", "sent_by_user_id"):
        op.drop_column("telegram_messages", name)
