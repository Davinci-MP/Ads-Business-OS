"""Add token_version, company_id, team_ids, and permissions to staff_users."""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "q6f7a8b9c0d1"
down_revision: Union[str, None] = "p5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("staff_users", sa.Column("token_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("staff_users", sa.Column("company_id", sa.Integer(), nullable=True))
    op.add_column("staff_users", sa.Column("team_ids", sa.JSON(), nullable=True))
    op.add_column("staff_users", sa.Column("permissions", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("staff_users", "permissions")
    op.drop_column("staff_users", "team_ids")
    op.drop_column("staff_users", "company_id")
    op.drop_column("staff_users", "token_version")
