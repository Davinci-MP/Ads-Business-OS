"""Kho & bán nguyên liệu: bảng material_* (D-113). Khách lẻ nằm ngoài bảng customers."""
from alembic import op
import sqlalchemy as sa

revision = "f2e3f4a5b6c7"
down_revision = "e1d2e3f4a5b6"
branch_labels = None
depends_on = None

_TABLES = (
    "material_settings", "material_fund_entries", "material_purchases", "material_sales",
    "material_ad_account_assignments", "material_vias", "material_buyers",
)


def _stamps():
    return [sa.Column("created_at", sa.DateTime(), nullable=False), sa.Column("updated_at", sa.DateTime(), nullable=False)]


def _fk(col, target):
    return sa.Column(col, sa.Integer(), sa.ForeignKey(target, ondelete="SET NULL"), nullable=True)


def upgrade():
    op.create_table(
        "material_buyers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("name_key", sa.String(255), nullable=False),
        sa.Column("contact", sa.String(255), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        _fk("linked_customer_id", "customers.id"),
        *_stamps(),
    )
    op.create_index("ix_material_buyers_name_key", "material_buyers", ["name_key"], unique=True)
    op.create_index("ix_material_buyers_linked_customer_id", "material_buyers", ["linked_customer_id"])

    op.create_table(
        "material_vias",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fb_uid", sa.String(64), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="LIVE"),
        _fk("customer_id", "customers.id"),
        _fk("buyer_id", "material_buyers.id"),
        sa.Column("fb_password_enc", sa.Text(), nullable=True),
        sa.Column("two_fa_enc", sa.Text(), nullable=True),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("email_password_enc", sa.Text(), nullable=True),
        sa.Column("backup_email", sa.String(255), nullable=True),
        sa.Column("cookie_enc", sa.Text(), nullable=True),
        sa.Column("token_enc", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("source_sheet_row", sa.Integer(), nullable=True),
        *_stamps(),
    )
    op.create_index("ix_material_vias_fb_uid", "material_vias", ["fb_uid"], unique=True)
    for col in ("status", "customer_id", "buyer_id"):
        op.create_index(f"ix_material_vias_{col}", "material_vias", [col])

    op.create_table(
        "material_ad_account_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("assigned_date", sa.Date(), nullable=True),
        sa.Column("via_fb_uid", sa.String(64), nullable=True),
        _fk("via_id", "material_vias.id"),
        sa.Column("ad_account_id", sa.String(64), nullable=False),
        sa.Column("account_name", sa.String(255), nullable=True),
        _fk("customer_id", "customers.id"),
        _fk("buyer_id", "material_buyers.id"),
        sa.Column("status", sa.String(8), nullable=False, server_default="LIVE"),
        sa.Column("flag_note", sa.String(64), nullable=True),
        sa.Column("source_key", sa.String(64), nullable=True, unique=True),
        *_stamps(),
    )
    for col in ("via_fb_uid", "via_id", "ad_account_id", "customer_id", "buyer_id"):
        op.create_index(f"ix_material_ad_account_assignments_{col}", "material_ad_account_assignments", [col])

    op.create_table(
        "material_sales",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sale_date", sa.Date(), nullable=False),
        sa.Column("month_key", sa.String(7), nullable=False),
        _fk("customer_id", "customers.id"),
        _fk("buyer_id", "material_buyers.id"),
        sa.Column("item_type", sa.String(8), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price_usd", sa.Numeric(20, 6), nullable=False),
        sa.Column("total_usd", sa.Numeric(20, 6), nullable=False),
        sa.Column("payment_status", sa.String(8), nullable=False, server_default="UNPAID"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("source_key", sa.String(64), nullable=True, unique=True),
        *_stamps(),
        sa.CheckConstraint("quantity > 0", name="ck_material_sales_qty_pos"),
    )
    for col in ("month_key", "customer_id", "buyer_id", "payment_status"):
        op.create_index(f"ix_material_sales_{col}", "material_sales", [col])

    op.create_table(
        "material_purchases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("purchase_date", sa.Date(), nullable=False),
        sa.Column("month_key", sa.String(7), nullable=False),
        sa.Column("item_category", sa.String(64), nullable=False),
        sa.Column("unit_price_vnd", sa.Numeric(20, 6), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("total_vnd", sa.Numeric(20, 6), nullable=False),
        sa.Column("payment_status", sa.String(8), nullable=False, server_default="PAID"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("source_key", sa.String(64), nullable=True, unique=True),
        *_stamps(),
        sa.CheckConstraint("quantity > 0", name="ck_material_purchases_qty_pos"),
    )
    op.create_index("ix_material_purchases_month_key", "material_purchases", ["month_key"])

    op.create_table(
        "material_fund_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("month_key", sa.String(7), nullable=False),
        sa.Column("amount_vnd", sa.Numeric(20, 6), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="DONE"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("source_key", sa.String(64), nullable=True, unique=True),
        *_stamps(),
    )
    op.create_index("ix_material_fund_entries_month_key", "material_fund_entries", ["month_key"])

    op.create_table(
        "material_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.String(255), nullable=False),
        sa.Column("updated_by", sa.String(120), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    for table in _TABLES:  # chỉ xoá bảng của module này; không đụng customers
        op.drop_table(table)
