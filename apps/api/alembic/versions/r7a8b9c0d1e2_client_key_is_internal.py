"""extension_client_keys.is_internal: tách Internal/Agency Key khỏi Customer Key

Revision ID: r7a8b9c0d1e2
Revises: q6f7a8b9c0d1
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa

revision = "r7a8b9c0d1e2"
down_revision = "q6f7a8b9c0d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Mặc định false: mọi khóa đã phát trước đây bị coi là khóa khách (fail-closed).
    op.add_column(
        "extension_client_keys",
        sa.Column("is_internal", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    with op.batch_alter_table("extension_client_keys") as batch:
        batch.drop_column("is_internal")
