"""Add audited merchant settlement requests.

Revision ID: 965ab1c4d7e0
Revises: 7a44f970b11c
"""
from alembic import op
import sqlalchemy as sa

revision = "965ab1c4d7e0"
down_revision = "7a44f970b11c"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "settlement_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("business_unit_id", sa.String(length=36), nullable=False),
        sa.Column("journal_entry_id", sa.String(length=36), nullable=True),
        sa.Column("reference", sa.String(length=80), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("requested_by", sa.String(length=36), nullable=False),
        sa.Column("reviewed_by", sa.String(length=36), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(length=255), nullable=False),
        sa.Column("payment_reference", sa.String(length=120), nullable=True),
        sa.Column("paid_by", sa.String(length=36), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("amount_minor > 0", name="ck_settlement_requests_amount_positive"),
        sa.CheckConstraint("status IN ('submitted', 'approved', 'rejected', 'paid')", name="ck_settlement_requests_status"),
        sa.ForeignKeyConstraint(["school_id", "journal_entry_id"], ["journal_entries.school_id", "journal_entries.id"], name="fk_settlement_requests_tenant_journal", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["paid_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], name="fk_settlement_requests_tenant_unit", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "business_unit_id", "idempotency_key", name="uq_settlement_requests_idempotency"),
        sa.UniqueConstraint("school_id", "business_unit_id", "reference", name="uq_settlement_requests_reference"),
        sa.UniqueConstraint("school_id", "id", name="uq_settlement_requests_school_id"),
    )
    op.create_index("ix_settlement_requests_unit_status", "settlement_requests", ["school_id", "business_unit_id", "status", "created_at"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
        CREATE OR REPLACE FUNCTION fyyapik_guard_settlement_request()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'Settlement audit records cannot be deleted' USING ERRCODE = '55000';
          END IF;
          IF ROW(OLD.school_id, OLD.business_unit_id, OLD.reference, OLD.idempotency_key, OLD.amount_minor, OLD.requested_by, OLD.created_at)
             IS DISTINCT FROM
             ROW(NEW.school_id, NEW.business_unit_id, NEW.reference, NEW.idempotency_key, NEW.amount_minor, NEW.requested_by, NEW.created_at) THEN
            RAISE EXCEPTION 'Settlement request details are immutable' USING ERRCODE = '55000';
          END IF;
          IF OLD.status = 'submitted' AND NEW.status IN ('approved', 'rejected') THEN
            IF NEW.reviewed_by IS NULL OR NEW.reviewed_at IS NULL THEN
              RAISE EXCEPTION 'Settlement review requires reviewer and timestamp' USING ERRCODE = '23514';
            END IF;
          ELSIF OLD.status = 'approved' AND NEW.status = 'paid' THEN
            IF NEW.paid_by IS NULL OR NEW.paid_at IS NULL OR NEW.payment_reference IS NULL OR NEW.journal_entry_id IS NULL THEN
              RAISE EXCEPTION 'Paid settlement requires payment evidence and journal' USING ERRCODE = '23514';
            END IF;
          ELSE
            RAISE EXCEPTION 'Invalid or duplicate settlement transition' USING ERRCODE = '55000';
          END IF;
          RETURN NEW;
        END;
        $$
        """)
        op.execute("CREATE TRIGGER fyyapik_settlement_request_guard BEFORE UPDATE OR DELETE ON settlement_requests FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_settlement_request()")


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT COUNT(*) FROM settlement_requests")).scalar_one():
        raise RuntimeError("Refusing destructive downgrade: settlement_requests contains financial history")
    if connection.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS fyyapik_settlement_request_guard ON settlement_requests")
        op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_settlement_request()")
    op.drop_index("ix_settlement_requests_unit_status", table_name="settlement_requests")
    op.drop_table("settlement_requests")
