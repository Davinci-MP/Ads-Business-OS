"""Reply context on group messages and AI customer suggestion on topup submissions (D-101)."""
from alembic import op
import sqlalchemy as sa

revision = "a7f8a9b0c1d2"
down_revision = "z6e7f8a9b0c1"
branch_labels = None
depends_on = None

MESSAGE_COLUMNS = (
    ("reply_to_message_id", sa.BigInteger()),
    ("reply_to_text", sa.Text()),
    ("reply_to_sender_name", sa.String(255)),
    ("reply_to_sender_telegram_id", sa.String(32)),
)
TOPUP_COLUMNS = (
    ("suggested_customer_id", sa.Integer()),
    ("suggested_confidence", sa.String(8)),
    ("match_reason", sa.Text()),
    ("sender_display_name", sa.String(255)),
)


def upgrade():
    for name, kind in MESSAGE_COLUMNS:
        op.add_column("telegram_messages", sa.Column(name, kind, nullable=True))
    for name, kind in TOPUP_COLUMNS:
        op.add_column("topup_submissions", sa.Column(name, kind, nullable=True))
    op.create_index("ix_topup_submissions_suggested_customer_id", "topup_submissions", ["suggested_customer_id"])


def downgrade():
    op.drop_index("ix_topup_submissions_suggested_customer_id", table_name="topup_submissions")
    for name, _ in reversed(TOPUP_COLUMNS):
        op.drop_column("topup_submissions", name)
    for name, _ in reversed(MESSAGE_COLUMNS):
        op.drop_column("telegram_messages", name)
