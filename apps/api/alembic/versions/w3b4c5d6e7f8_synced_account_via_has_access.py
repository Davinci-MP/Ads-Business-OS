"""Thêm synced_ad_accounts.via_has_access (TK trong BM chưa gắn quyền cho VIA).

Chỉ thêm cột nullable, không phá dữ liệu. Reversible.

Revision ID: w3b4c5d6e7f8
Revises: v2a3b4c5d6e7
Create Date: 2026-12-06 23:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "w3b4c5d6e7f8"
down_revision = "v2a3b4c5d6e7"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("synced_ad_accounts", sa.Column("via_has_access", sa.Boolean(), nullable=True))


def downgrade():
    op.drop_column("synced_ad_accounts", "via_has_access")
