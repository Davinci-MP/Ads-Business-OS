"""Widen setting keys without truncating existing data on downgrade."""
from alembic import op
import sqlalchemy as sa

revision = "p5e6f7a8b9c0"
down_revision = "o4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("app_settings") as batch:
        batch.alter_column("key", existing_type=sa.String(64), type_=sa.String(128), existing_nullable=False)


def downgrade():
    settings = sa.table("app_settings", sa.column("key", sa.String(128)))
    if op.get_bind().execute(sa.select(settings.c.key).where(sa.func.length(settings.c.key) > 64).limit(1)).first():
        raise RuntimeError("Cannot shrink app_settings.key: keys longer than 64 characters must be resolved first.")
    with op.batch_alter_table("app_settings") as batch:
        batch.alter_column("key", existing_type=sa.String(128), type_=sa.String(64), existing_nullable=False)
