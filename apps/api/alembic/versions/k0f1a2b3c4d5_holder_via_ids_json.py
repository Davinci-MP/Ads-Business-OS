"""Thêm holder_via_ids_json cho synced_bms, synced_ad_accounts, synced_pages.

Revision ID: k0f1a2b3c4d5
Revises: j9e0f1a2b3c4
Create Date: 2026-12-01 21:00:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "k0f1a2b3c4d5"
down_revision: Union[str, None] = "j9e0f1a2b3c4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("synced_bms", sa.Column("holder_via_ids_json", sa.Text(), nullable=True))
    op.add_column("synced_ad_accounts", sa.Column("holder_via_ids_json", sa.Text(), nullable=True))
    op.add_column("synced_pages", sa.Column("holder_via_ids_json", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("synced_pages", "holder_via_ids_json")
    op.drop_column("synced_ad_accounts", "holder_via_ids_json")
    op.drop_column("synced_bms", "holder_via_ids_json")
