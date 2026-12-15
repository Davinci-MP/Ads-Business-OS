"""Group media capture, background bill-scan queue and AI fields on topup submissions (D-099)."""
from alembic import op
import sqlalchemy as sa

revision = "z6e7f8a9b0c1"
down_revision = "y5d6e7f8a9b0"
branch_labels = None
depends_on = None

MESSAGE_COLUMNS = (
    ("group_title", sa.String(255)),
    ("sender_username", sa.String(64)),
    ("media_type", sa.String(16)),
    ("telegram_file_id", sa.String(256)),
    ("media_mime", sa.String(64)),
    ("bill_scan_status", sa.String(16)),
)
TOPUP_COLUMNS = (
    ("telegram_message_id", sa.BigInteger()),
    ("amount", sa.Numeric(20, 6)),
    ("currency", sa.String(8)),
    ("ai_amount", sa.Numeric(20, 6)),
    ("ai_currency", sa.String(8)),
    ("bank_or_wallet", sa.String(128)),
    ("transaction_ref", sa.String(128)),
    ("transfer_content", sa.Text()),
    ("ai_confidence", sa.Numeric(5, 4)),
    ("ai_summary", sa.Text()),
    ("duplicate_warning", sa.Text()),
)


def upgrade():
    for name, kind in MESSAGE_COLUMNS:
        op.add_column("telegram_messages", sa.Column(name, kind, nullable=True))
    op.add_column("telegram_messages", sa.Column("bill_scan_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.create_index("ix_telegram_messages_bill_scan_status", "telegram_messages", ["bill_scan_status"])
    for name, kind in TOPUP_COLUMNS:
        op.add_column("topup_submissions", sa.Column(name, kind, nullable=True))
    op.add_column("topup_submissions", sa.Column("source", sa.String(16), nullable=False, server_default="LEADER"))
    # SQLite không thêm được FK bằng ALTER; khóa ngoại thực thi ở tầng ORM, cột vẫn nullable và có chỉ mục.
    op.add_column("topup_submissions", sa.Column("ledger_transaction_id", sa.Integer(), nullable=True))
    op.create_index("ix_topup_submissions_transaction_ref", "topup_submissions", ["transaction_ref"])
    op.create_index("uq_topup_group_message", "topup_submissions", ["group_chat_id", "telegram_message_id"], unique=True)


def downgrade():
    op.drop_index("uq_topup_group_message", table_name="topup_submissions")
    op.drop_index("ix_topup_submissions_transaction_ref", table_name="topup_submissions")
    for name in ("ledger_transaction_id", "source", *(n for n, _ in reversed(TOPUP_COLUMNS))):
        op.drop_column("topup_submissions", name)
    op.drop_index("ix_telegram_messages_bill_scan_status", table_name="telegram_messages")
    for name in ("bill_scan_attempts", *(n for n, _ in reversed(MESSAGE_COLUMNS))):
        op.drop_column("telegram_messages", name)
