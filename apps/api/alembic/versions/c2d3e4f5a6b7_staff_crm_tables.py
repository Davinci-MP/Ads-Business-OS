"""Tạo bảng staff_members và staff_customer_assignments cho CRM Quản lý Nhân viên.

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
Create Date: 2026-11-30 18:30:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "c2d3e4f5a6b7"
down_revision = "b1c2d3e4f5a6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "staff_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("phone", sa.String(length=64), nullable=True),
        sa.Column("telegram_chat_id", sa.String(length=64), nullable=True),
        sa.Column("telegram_username", sa.String(length=64), nullable=True),
        sa.Column("role_title", sa.String(length=64), nullable=False, server_default="CSKH"),
        sa.Column("joined_at", sa.Date(), nullable=True),
        sa.Column("base_salary", sa.Numeric(18, 2), nullable=False, server_default="0.00"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="ACTIVE"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("staff_users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_staff_members_telegram_chat_id", "staff_members", ["telegram_chat_id"])

    op.create_table(
        "staff_customer_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("staff_id", sa.Integer(), sa.ForeignKey("staff_members.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("acquisition_type", sa.String(length=32), nullable=False, server_default="COMPANY_ASSIGNED"),
        sa.Column("commission_basis", sa.String(length=32), nullable=False, server_default="ON_SERVICE_FEE"),
        sa.Column("commission_rate", sa.Numeric(6, 4), nullable=False, server_default="0.0000"),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("staff_id", "customer_id", name="uq_staff_customer_assignment"),
    )
    op.create_index("ix_staff_customer_assignments_staff_id", "staff_customer_assignments", ["staff_id"])
    op.create_index("ix_staff_customer_assignments_customer_id", "staff_customer_assignments", ["customer_id"])


def downgrade():
    op.drop_index("ix_staff_customer_assignments_customer_id", table_name="staff_customer_assignments")
    op.drop_index("ix_staff_customer_assignments_staff_id", table_name="staff_customer_assignments")
    op.drop_table("staff_customer_assignments")
    op.drop_index("ix_staff_members_telegram_chat_id", table_name="staff_members")
    op.drop_table("staff_members")
