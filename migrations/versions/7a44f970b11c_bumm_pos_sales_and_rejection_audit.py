"""Add tenant-scoped business units, POS sales, inventory, and attempt audit.

Revision ID: 7a44f970b11c
Revises: e7707135743d
Create Date: 2026-12-22
"""
from alembic import op
from datetime import datetime, timezone
import sqlalchemy as sa
import uuid


revision = "7a44f970b11c"
down_revision = "e7707135743d"
branch_labels = None
depends_on = None


def upgrade():
    # The composite key lets a business unit reference only a school that
    # belongs to that exact foundation, including when writes bypass services.
    with op.batch_alter_table("schools") as batch:
        batch.create_unique_constraint("uq_schools_organization_id", ["organization_id", "id"])
    with op.batch_alter_table("wallets") as batch:
        batch.add_column(sa.Column("per_transaction_limit_minor", sa.BigInteger(), nullable=False, server_default="0"))
        batch.drop_constraint("ck_wallets_limits_nonnegative", type_="check")
        batch.create_check_constraint(
            "ck_wallets_limits_nonnegative",
            "daily_limit_minor >= 0 AND weekly_limit_minor >= 0 AND per_transaction_limit_minor >= 0",
        )
        batch.drop_constraint("ck_wallets_status", type_="check")
        batch.create_check_constraint(
            "ck_wallets_status",
            "status IN ('active', 'frozen', 'suspended', 'blocked', 'closed')",
        )

    op.create_table(
        "business_units",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=180), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("pos_mode", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("pos_mode IN ('retail', 'canteen')", name="ck_business_units_pos_mode"),
        sa.CheckConstraint("status IN ('active', 'inactive', 'suspended')", name="ck_business_units_status"),
        sa.ForeignKeyConstraint(["organization_id", "school_id"], ["schools.organization_id", "schools.id"], name="fk_business_units_tenant_school", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "id", name="uq_business_units_school_id"),
        sa.UniqueConstraint("school_id", "slug", name="uq_business_units_school_slug"),
    )
    op.create_index("ix_business_units_org_status", "business_units", ["organization_id", "status"])

    op.create_table(
        "business_unit_memberships",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("role IN ('admin', 'manager', 'cashier', 'inventory_staff')", name="ck_bumm_memberships_role"),
        sa.CheckConstraint("status IN ('active', 'suspended')", name="ck_bumm_memberships_status"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], name="fk_bumm_memberships_tenant_unit", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "business_unit_id", "user_id", name="uq_bumm_memberships_unit_user"),
    )
    op.create_index("ix_bumm_memberships_user_school", "business_unit_memberships", ["user_id", "school_id", "status"])

    op.create_table(
        "products",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("sku", sa.String(length=64), nullable=False),
        sa.Column("barcode", sa.String(length=96), nullable=True),
        sa.Column("name", sa.String(length=180), nullable=False),
        sa.Column("unit_price_minor", sa.BigInteger(), nullable=False),
        sa.Column("stock_quantity", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("unit_price_minor > 0 AND stock_quantity >= 0", name="ck_products_price_stock"),
        sa.CheckConstraint("status IN ('active', 'inactive')", name="ck_products_status"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], name="fk_products_tenant_unit", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "business_unit_id", "barcode", name="uq_products_unit_barcode"),
        sa.UniqueConstraint("school_id", "business_unit_id", "id", name="uq_products_tenant_unit_id"),
        sa.UniqueConstraint("school_id", "business_unit_id", "sku", name="uq_products_unit_sku"),
    )
    op.create_index("ix_products_unit_name", "products", ["school_id", "business_unit_id", "name"])

    op.create_table(
        "sales_transactions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("wallet_id", sa.String(length=36), nullable=False),
        sa.Column("wallet_transaction_id", sa.String(length=36), nullable=False),
        sa.Column("reference", sa.String(length=80), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("pos_mode", sa.String(length=20), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("cashier_user_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount_minor > 0", name="ck_sales_amount_positive"),
        sa.CheckConstraint("pos_mode IN ('retail', 'canteen')", name="ck_sales_pos_mode"),
        sa.CheckConstraint("status IN ('posted', 'reversed')", name="ck_sales_status"),
        sa.ForeignKeyConstraint(["cashier_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], name="fk_sales_tenant_unit", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "wallet_id"], ["wallets.school_id", "wallets.id"], name="fk_sales_tenant_wallet", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "wallet_transaction_id"], ["wallet_transactions.school_id", "wallet_transactions.id"], name="fk_sales_tenant_wallet_transaction", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "business_unit_id", "idempotency_key", name="uq_sales_unit_idempotency"),
        sa.UniqueConstraint("school_id", "business_unit_id", "reference", name="uq_sales_unit_reference"),
        sa.UniqueConstraint("school_id", "id", name="uq_sales_school_id"),
    )
    op.create_index("ix_sales_unit_created", "sales_transactions", ["school_id", "business_unit_id", "created_at"])

    op.create_table(
        "sales_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("sales_transaction_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("quantity", sa.BigInteger(), nullable=False),
        sa.Column("unit_price_minor", sa.BigInteger(), nullable=False),
        sa.Column("subtotal_minor", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("quantity > 0 AND unit_price_minor > 0 AND subtotal_minor = quantity * unit_price_minor", name="ck_sales_items_amounts"),
        sa.ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], name="fk_sales_items_tenant_sale", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id", "product_id"], ["products.school_id", "products.business_unit_id", "products.id"], name="fk_sales_items_tenant_product", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sales_items_sale", "sales_items", ["school_id", "sales_transaction_id"])

    op.create_table(
        "inventory_movements",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("product_id", sa.String(length=36), nullable=False),
        sa.Column("sales_transaction_id", sa.String(length=36), nullable=True),
        sa.Column("quantity_delta", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("quantity_delta != 0", name="ck_inventory_movement_nonzero"),
        sa.CheckConstraint("reason IN ('sale', 'restock', 'adjustment', 'return')", name="ck_inventory_movement_reason"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id", "product_id"], ["products.school_id", "products.business_unit_id", "products.id"], name="fk_inventory_tenant_product", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], name="fk_inventory_tenant_sale", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_inventory_product_created", "inventory_movements", ["school_id", "product_id", "created_at"])

    op.create_table(
        "purchase_attempts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("wallet_id", sa.String(length=36), nullable=True),
        sa.Column("sales_transaction_id", sa.String(length=36), nullable=True),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("pos_mode", sa.String(length=20), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("rejection_reason", sa.String(length=40), nullable=True),
        sa.Column("wallet_balance_minor", sa.BigInteger(), nullable=True),
        sa.Column("daily_remaining_minor", sa.BigInteger(), nullable=True),
        sa.Column("cashier_user_id", sa.String(length=36), nullable=False),
        sa.Column("device_reference", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount_minor >= 0", name="ck_purchase_attempts_amount_nonnegative"),
        sa.CheckConstraint("pos_mode IN ('retail', 'canteen')", name="ck_purchase_attempts_pos_mode"),
        sa.CheckConstraint("status IN ('authorized', 'rejected')", name="ck_purchase_attempts_status"),
        sa.CheckConstraint("rejection_reason IS NULL OR rejection_reason IN ('insufficient_balance', 'daily_limit_exceeded', 'transaction_limit_exceeded', 'wallet_frozen', 'wallet_blocked', 'card_inactive', 'card_blocked', 'unauthorized_device', 'invalid_merchant', 'product_unavailable', 'insufficient_stock', 'network_error', 'other')", name="ck_purchase_attempts_reason"),
        sa.ForeignKeyConstraint(["cashier_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], name="fk_purchase_attempts_tenant_unit", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], name="fk_purchase_attempts_tenant_sale", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "wallet_id"], ["wallets.school_id", "wallets.id"], name="fk_purchase_attempts_tenant_wallet", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "business_unit_id", "idempotency_key", name="uq_purchase_attempts_unit_idempotency"),
    )
    op.create_index("ix_purchase_attempts_unit_status_created", "purchase_attempts", ["school_id", "business_unit_id", "status", "created_at"])
    op.create_index("ix_purchase_attempts_wallet_created", "purchase_attempts", ["school_id", "wallet_id", "created_at"])

    # Provision the merchant settlement liability account for existing schools;
    # no wallet balance is changed and no sales are posted by this migration.
    connection = op.get_bind()
    schools = connection.execute(sa.text("SELECT id, currency FROM schools")).all()
    existing_codes = {
        (school_id, code)
        for school_id, code in connection.execute(sa.text("SELECT school_id, code FROM ledger_accounts WHERE code = '2300'")).all()
    }
    now = datetime.now(timezone.utc)
    for school_id, currency in schools:
        if (school_id, "2300") not in existing_codes:
            connection.execute(sa.text(
                "INSERT INTO ledger_accounts (id, school_id, code, name, account_type, currency, is_system, created_at, updated_at) "
                "VALUES (:id, :school_id, '2300', 'Utang penjualan merchant', 'liability', :currency, :is_system, :created_at, :updated_at)"
            ), {
                "id": str(uuid.uuid4()),
                "school_id": school_id,
                "currency": currency,
                "is_system": True,
                "created_at": now,
                "updated_at": now,
            })

    if connection.dialect.name == "postgresql":
        op.execute("""
        CREATE OR REPLACE FUNCTION fyyapik_guard_pos_audit_record()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'POS sales and audit records are immutable; use a compensating transaction'
            USING ERRCODE = '55000';
        END;
        $$
        """)
        for table_name in ("sales_transactions", "sales_items", "inventory_movements", "purchase_attempts"):
            op.execute(
                f"CREATE TRIGGER fyyapik_{table_name}_immutable "
                f"BEFORE UPDATE OR DELETE ON {table_name} "
                "FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_pos_audit_record()"
            )


def downgrade():
    connection = op.get_bind()
    for table_name in (
        "purchase_attempts", "inventory_movements", "sales_items", "sales_transactions",
        "products", "business_unit_memberships", "business_units",
    ):
        if connection.execute(sa.text(f"SELECT COUNT(*) FROM {table_name}")).scalar_one():
            raise RuntimeError(
                f"Refusing destructive downgrade: {table_name} contains data. Export and migrate it before rollback."
            )
    if connection.dialect.name == "postgresql":
        for table_name in ("sales_transactions", "sales_items", "inventory_movements", "purchase_attempts"):
            op.execute(f"DROP TRIGGER IF EXISTS fyyapik_{table_name}_immutable ON {table_name}")
        op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_pos_audit_record()")
    op.drop_index("ix_purchase_attempts_wallet_created", table_name="purchase_attempts")
    op.drop_index("ix_purchase_attempts_unit_status_created", table_name="purchase_attempts")
    op.drop_table("purchase_attempts")
    op.drop_index("ix_inventory_product_created", table_name="inventory_movements")
    op.drop_table("inventory_movements")
    op.drop_index("ix_sales_items_sale", table_name="sales_items")
    op.drop_table("sales_items")
    op.drop_index("ix_sales_unit_created", table_name="sales_transactions")
    op.drop_table("sales_transactions")
    op.drop_index("ix_products_unit_name", table_name="products")
    op.drop_table("products")
    op.drop_index("ix_bumm_memberships_user_school", table_name="business_unit_memberships")
    op.drop_table("business_unit_memberships")
    op.drop_index("ix_business_units_org_status", table_name="business_units")
    op.drop_table("business_units")
    with op.batch_alter_table("wallets") as batch:
        batch.drop_constraint("ck_wallets_limits_nonnegative", type_="check")
        batch.create_check_constraint("ck_wallets_limits_nonnegative", "daily_limit_minor >= 0 AND weekly_limit_minor >= 0")
        batch.drop_constraint("ck_wallets_status", type_="check")
        batch.create_check_constraint("ck_wallets_status", "status IN ('active', 'suspended', 'blocked', 'closed')")
        batch.drop_column("per_transaction_limit_minor")
    with op.batch_alter_table("schools") as batch:
        batch.drop_constraint("uq_schools_organization_id", type_="unique")
