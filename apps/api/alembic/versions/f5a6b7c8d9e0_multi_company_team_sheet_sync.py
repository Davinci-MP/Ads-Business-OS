"""Create teams and staff_team_assignments tables, plus customer team & public_sheet_url columns."""

from alembic import op
import sqlalchemy as sa


revision = "f5a6b7c8d9e0"
down_revision = "e4f5a6b7c8d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "teams",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("company_name", sa.String(length=200), nullable=True),
        sa.Column("sheet_url", sa.String(length=1024), nullable=True),
        sa.Column("spreadsheet_id", sa.String(length=128), nullable=True),
        sa.Column("last_sheet_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("name", name="uq_teams_name"),
    )
    op.create_index("ix_teams_spreadsheet_id", "teams", ["spreadsheet_id"])

    op.create_table(
        "staff_team_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("staff_id", sa.Integer(), sa.ForeignKey("staff_members.id", ondelete="CASCADE"), nullable=False),
        sa.Column("team_id", sa.Integer(), sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
        sa.Column("manage_full_team", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("commission_basis", sa.String(length=32), nullable=False, server_default="ON_SERVICE_FEE"),
        sa.Column("commission_rate", sa.Numeric(6, 4), nullable=False, server_default="0.0000"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("staff_id", "team_id", name="uq_staff_team_assignment"),
    )
    op.create_index("ix_staff_team_assignments_staff_id", "staff_team_assignments", ["staff_id"])
    op.create_index("ix_staff_team_assignments_team_id", "staff_team_assignments", ["team_id"])

    op.add_column("customers", sa.Column("team_id", sa.Integer(), nullable=True))
    op.add_column("customers", sa.Column("public_sheet_url", sa.String(length=1024), nullable=True))
    op.add_column("customers", sa.Column("public_sheet_url_source", sa.String(length=32), nullable=True))
    op.add_column(
        "customers",
        sa.Column("public_sheet_url_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_customers_team_id", "customers", ["team_id"])


def downgrade() -> None:
    op.drop_index("ix_customers_team_id", table_name="customers")
    op.drop_column("customers", "public_sheet_url_locked")
    op.drop_column("customers", "public_sheet_url_source")
    op.drop_column("customers", "public_sheet_url")
    op.drop_column("customers", "team_id")

    op.drop_index("ix_staff_team_assignments_team_id", table_name="staff_team_assignments")
    op.drop_index("ix_staff_team_assignments_staff_id", table_name="staff_team_assignments")
    op.drop_table("staff_team_assignments")

    op.drop_index("ix_teams_spreadsheet_id", table_name="teams")
    op.drop_table("teams")
