"""Thêm internal_sheet_url và internal_sheet_tab_name cho customers.

Revision ID: l1a2b3c4d5e6
Revises: k0f1a2b3c4d5
Create Date: 2026-12-01 22:15:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "l1a2b3c4d5e6"
down_revision: Union[str, None] = "k0f1a2b3c4d5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("internal_sheet_url", sa.Text(), nullable=True))
    op.add_column("customers", sa.Column("internal_sheet_tab_name", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("customers", "internal_sheet_tab_name")
    op.drop_column("customers", "internal_sheet_url")
