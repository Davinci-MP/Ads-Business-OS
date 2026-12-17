"""Tỉ giá USDT + trạng thái ghi Sheet khách xem cho bill AI (D-112)."""
from alembic import op
import sqlalchemy as sa

revision = "e1d2e3f4a5b6"
down_revision = "d0c1d2e3f4a5"
branch_labels = None
depends_on = None

_COLUMNS = (
    "exchange_rate", "converted_vnd_amount", "sheet_sync_status", "sheet_tab_name",
    "sheet_row", "sheet_synced_at", "sheet_sync_error",
)


def upgrade():
    with op.batch_alter_table("topup_submissions") as batch:
        batch.add_column(sa.Column("exchange_rate", sa.Numeric(20, 6), nullable=True))
        batch.add_column(sa.Column("converted_vnd_amount", sa.Numeric(20, 6), nullable=True))
        batch.add_column(sa.Column("sheet_sync_status", sa.String(16), nullable=True))
        batch.add_column(sa.Column("sheet_tab_name", sa.String(255), nullable=True))
        batch.add_column(sa.Column("sheet_row", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("sheet_synced_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("sheet_sync_error", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("topup_submissions") as batch:
        for name in reversed(_COLUMNS):
            batch.drop_column(name)
