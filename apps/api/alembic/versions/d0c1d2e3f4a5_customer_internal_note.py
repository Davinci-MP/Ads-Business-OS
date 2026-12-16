"""Ghi chú nội bộ của khách hiển thị ở cột phải /inbox (D-107)."""
from alembic import op
import sqlalchemy as sa

revision = "d0c1d2e3f4a5"
down_revision = "c9b0c1d2e3f4"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("customers") as batch:
        batch.add_column(sa.Column("internal_note", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("customers") as batch:
        batch.drop_column("internal_note")
