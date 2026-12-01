"""Tạo bảng extension_access_keys cho Key cá nhân Extension ADS.

Revision ID: j9e0f1a2b3c4
Revises: i8d9e0f1a2b3
Create Date: 2026-12-01 15:40:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "j9e0f1a2b3c4"
down_revision: Union[str, None] = "i8d9e0f1a2b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "extension_access_keys",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("key_value", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), server_default="CUSTOMER", nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=True),
        sa.Column("staff_id", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("use_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["staff_id"], ["staff_members.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_extension_access_keys_key_value", "extension_access_keys", ["key_value"], unique=True)
    op.create_index("ix_extension_access_keys_customer_id", "extension_access_keys", ["customer_id"], unique=False)
    op.create_index("ix_extension_access_keys_staff_id", "extension_access_keys", ["staff_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_extension_access_keys_staff_id", table_name="extension_access_keys")
    op.drop_index("ix_extension_access_keys_customer_id", table_name="extension_access_keys")
    op.drop_index("ix_extension_access_keys_key_value", table_name="extension_access_keys")
    op.drop_table("extension_access_keys")
