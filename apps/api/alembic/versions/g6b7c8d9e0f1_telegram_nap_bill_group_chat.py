"""Add group_chat_id, partner_leader_ids_json and topup_submissions table."""

from alembic import op
import sqlalchemy as sa


revision = "g6b7c8d9e0f1"
down_revision = "f5a6b7c8d9e0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("teams", sa.Column("group_chat_id", sa.String(length=64), nullable=True))
    op.add_column("teams", sa.Column("partner_leader_ids_json", sa.Text(), nullable=True))
    op.create_index("ix_teams_group_chat_id", "teams", ["group_chat_id"])

    op.add_column("customers", sa.Column("group_chat_id", sa.String(length=64), nullable=True))
    op.create_index("ix_customers_group_chat_id", "customers", ["group_chat_id"])

    op.create_table(
        "topup_submissions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("team_id", sa.Integer(), sa.ForeignKey("teams.id", ondelete="SET NULL"), nullable=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("group_chat_id", sa.String(length=64), nullable=True),
        sa.Column("sender_user_id", sa.String(length=64), nullable=True),
        sa.Column("sender_username", sa.String(length=128), nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("telegram_file_id", sa.String(length=256), nullable=True),
        sa.Column("txid", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("reviewed_by", sa.String(length=128), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_topup_submissions_team_id", "topup_submissions", ["team_id"])
    op.create_index("ix_topup_submissions_customer_id", "topup_submissions", ["customer_id"])
    op.create_index("ix_topup_submissions_group_chat_id", "topup_submissions", ["group_chat_id"])
    op.create_index("ix_topup_submissions_status", "topup_submissions", ["status"])
    op.create_index("ix_topup_submissions_created_at", "topup_submissions", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_topup_submissions_created_at", table_name="topup_submissions")
    op.drop_index("ix_topup_submissions_status", table_name="topup_submissions")
    op.drop_index("ix_topup_submissions_group_chat_id", table_name="topup_submissions")
    op.drop_index("ix_topup_submissions_customer_id", table_name="topup_submissions")
    op.drop_index("ix_topup_submissions_team_id", table_name="topup_submissions")
    op.drop_table("topup_submissions")

    op.drop_index("ix_customers_group_chat_id", table_name="customers")
    op.drop_column("customers", "group_chat_id")

    op.drop_index("ix_teams_group_chat_id", table_name="teams")
    op.drop_column("teams", "partner_leader_ids_json")
    op.drop_column("teams", "group_chat_id")
