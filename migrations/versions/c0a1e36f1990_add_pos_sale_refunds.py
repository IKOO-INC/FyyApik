"""Add immutable full POS sale refund events.

Revision ID: c0a1e36f1990
Revises: b37b3d2085e1
"""
from alembic import op
import sqlalchemy as sa

revision = "c0a1e36f1990"
down_revision = "b37b3d2085e1"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sale_refunds",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("sales_transaction_id", sa.String(length=36), nullable=False),
        sa.Column("wallet_transaction_id", sa.String(length=36), nullable=False),
        sa.Column("journal_entry_id", sa.String(length=36), nullable=False),
        sa.Column("reference", sa.String(length=80), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("processed_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount_minor > 0", name="ck_sale_refunds_amount_positive"),
        sa.ForeignKeyConstraint(["processed_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], name="fk_sale_refunds_tenant_unit", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], name="fk_sale_refunds_tenant_sale", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "wallet_transaction_id"], ["wallet_transactions.school_id", "wallet_transactions.id"], name="fk_sale_refunds_tenant_wallet_transaction", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "journal_entry_id"], ["journal_entries.school_id", "journal_entries.id"], name="fk_sale_refunds_tenant_journal", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "business_unit_id", "sales_transaction_id", name="uq_sale_refunds_sale_once"),
        sa.UniqueConstraint("school_id", "idempotency_key", name="uq_sale_refunds_idempotency"),
        sa.UniqueConstraint("school_id", "reference", name="uq_sale_refunds_reference"),
    )
    op.create_index("ix_sale_refunds_unit_created", "sale_refunds", ["school_id", "business_unit_id", "created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
        CREATE OR REPLACE FUNCTION fyyapik_guard_sale_refund()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'Sale refund audit records are immutable' USING ERRCODE = '55000';
        END;
        $$
        """)
        op.execute("CREATE TRIGGER fyyapik_sale_refund_guard BEFORE UPDATE OR DELETE ON sale_refunds FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_sale_refund()")
        op.execute("""
        CREATE OR REPLACE FUNCTION fyyapik_validate_sale_refund_insert()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE sale_amount bigint; sale_status text; wallet_amount bigint; wallet_kind text;
                wallet_status text; wallet_journal text; journal_status text;
        BEGIN
          SELECT amount_minor, status INTO sale_amount, sale_status
            FROM sales_transactions
           WHERE school_id = NEW.school_id AND business_unit_id = NEW.business_unit_id AND id = NEW.sales_transaction_id;
          IF NOT FOUND OR sale_status <> 'posted' OR sale_amount <> NEW.amount_minor THEN
            RAISE EXCEPTION 'Refund must match the full posted sale' USING ERRCODE = '23514';
          END IF;
          SELECT amount_minor, kind, status, journal_entry_id INTO wallet_amount, wallet_kind, wallet_status, wallet_journal
            FROM wallet_transactions WHERE school_id = NEW.school_id AND id = NEW.wallet_transaction_id;
          IF NOT FOUND OR wallet_amount <> NEW.amount_minor OR wallet_kind <> 'refund' OR wallet_status <> 'posted' OR wallet_journal <> NEW.journal_entry_id THEN
            RAISE EXCEPTION 'Refund must match a posted wallet credit' USING ERRCODE = '23514';
          END IF;
          SELECT status INTO journal_status FROM journal_entries WHERE school_id = NEW.school_id AND id = NEW.journal_entry_id;
          IF NOT FOUND OR journal_status <> 'posted' THEN
            RAISE EXCEPTION 'Refund requires a posted journal' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END;
        $$
        """)
        op.execute("CREATE TRIGGER fyyapik_sale_refund_insert_guard BEFORE INSERT ON sale_refunds FOR EACH ROW EXECUTE FUNCTION fyyapik_validate_sale_refund_insert()")


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT COUNT(*) FROM sale_refunds")).scalar_one():
        raise RuntimeError("Refusing destructive downgrade: sale refund history exists")
    if connection.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS fyyapik_sale_refund_insert_guard ON sale_refunds")
        op.execute("DROP FUNCTION IF EXISTS fyyapik_validate_sale_refund_insert()")
        op.execute("DROP TRIGGER IF EXISTS fyyapik_sale_refund_guard ON sale_refunds")
        op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_sale_refund()")
    op.drop_index("ix_sale_refunds_unit_created", table_name="sale_refunds")
    op.drop_table("sale_refunds")
