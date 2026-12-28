"""Cờ tạm ngưng báo cáo ngày theo khách (D-131)."""
from alembic import op
import sqlalchemy as sa

revision = "a3f4a5b6c7d8"
down_revision = "f2e3f4a5b6c7"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("customers") as batch:
        batch.add_column(sa.Column("daily_report_paused", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table("customers") as batch:
        batch.drop_column("daily_report_paused")
