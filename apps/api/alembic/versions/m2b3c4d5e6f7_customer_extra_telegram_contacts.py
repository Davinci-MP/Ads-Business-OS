"""Thêm extra_telegram_contacts_json cho customers (nhiều Telegram cho 1 khách hàng).

Revision ID: m2b3c4d5e6f7
Revises: l1a2b3c4d5e6
Create Date: 2026-12-01 23:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "m2b3c4d5e6f7"
down_revision: Union[str, None] = "l1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("extra_telegram_contacts_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("customers", "extra_telegram_contacts_json")
