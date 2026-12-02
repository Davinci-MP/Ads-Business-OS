"""Track BM invitations and confirmed account grants; reversible."""
from alembic import op
import sqlalchemy as sa

revision = "n3c4d5e6f7a8"
down_revision = "m2b3c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("bm_share_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("customer_id", sa.Integer(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("ad_account_id", sa.Integer(), sa.ForeignKey("ad_accounts.id"), nullable=False),
        sa.Column("via_id", sa.Integer(), sa.ForeignKey("via_profiles.id"), nullable=False),
        sa.Column("business_id", sa.String(64), nullable=False),
        sa.Column("share_mode", sa.String(16), nullable=False),
        sa.Column("target_value", sa.String(254), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("tasks", sa.JSON(), nullable=False),
        sa.Column("business_user_id", sa.String(64)), sa.Column("invite_link", sa.Text()),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("error_code", sa.String(64)), sa.Column("error_message", sa.Text()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("staff_users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("active_key", sa.String(64), unique=True),
        sa.Column("processing_at", sa.DateTime(timezone=True)),
        sa.Column("phase", sa.String(32), nullable=False),
        sa.Column("assignment_id", sa.Integer(), sa.ForeignKey("ad_account_assignments.id")),
        sa.Column("assignment_created", sa.Boolean(), nullable=False),
        sa.Column("pending_outbox_id", sa.Integer(), sa.ForeignKey("telegram_outbox.id")),
        sa.Column("assigned_outbox_id", sa.Integer(), sa.ForeignKey("telegram_outbox.id")))
    for column in ("customer_id", "ad_account_id", "status"):
        op.create_index(f"ix_bm_share_requests_{column}", "bm_share_requests", [column])


def downgrade():
    op.drop_table("bm_share_requests")
