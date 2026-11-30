"""Thêm cột staff_customer_scope cho bảng telegram_bot_configs để phân quyền nhân viên theo khách hàng.

Revision ID: b1c2d3e4f5a6
Revises: a0b1c2d3e4f5
Create Date: 2026-11-30 18:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "b1c2d3e4f5a6"
down_revision = "a0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "telegram_bot_configs",
        sa.Column("staff_customer_scope", sa.Text(), nullable=True),
    )


def downgrade():
    op.drop_column("telegram_bot_configs", "staff_customer_scope")
