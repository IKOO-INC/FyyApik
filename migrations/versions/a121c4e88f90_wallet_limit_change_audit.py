"""Add immutable audit history for wallet spending limit changes.

Revision ID: a121c4e88f90
Revises: 965ab1c4d7e0
"""
from alembic import op
import sqlalchemy as sa

revision = "a121c4e88f90"
down_revision = "965ab1c4d7e0"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "wallet_limit_changes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("wallet_id", sa.String(length=36), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=False),
        sa.Column("previous_daily_limit_minor", sa.BigInteger(), nullable=False),
        sa.Column("new_daily_limit_minor", sa.BigInteger(), nullable=False),
        sa.Column("previous_weekly_limit_minor", sa.BigInteger(), nullable=False),
        sa.Column("new_weekly_limit_minor", sa.BigInteger(), nullable=False),
        sa.Column("previous_per_transaction_limit_minor", sa.BigInteger(), nullable=False),
        sa.Column("new_per_transaction_limit_minor", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("previous_daily_limit_minor >= 0 AND new_daily_limit_minor >= 0 AND previous_weekly_limit_minor >= 0 AND new_weekly_limit_minor >= 0 AND previous_per_transaction_limit_minor >= 0 AND new_per_transaction_limit_minor >= 0", name="ck_wallet_limit_changes_nonnegative"),
        sa.ForeignKeyConstraint(["school_id", "wallet_id"], ["wallets.school_id", "wallets.id"], name="fk_wallet_limit_changes_tenant_wallet", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["school_id", "student_id"], ["students.school_id", "students.id"], name="fk_wallet_limit_changes_tenant_student", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_wallet_limit_changes_wallet_created", "wallet_limit_changes", ["school_id", "wallet_id", "created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
        CREATE OR REPLACE FUNCTION fyyapik_guard_wallet_limit_change()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'Wallet limit audit records are immutable' USING ERRCODE = '55000';
        END;
        $$
        """)
        op.execute("CREATE TRIGGER fyyapik_wallet_limit_change_guard BEFORE UPDATE OR DELETE ON wallet_limit_changes FOR EACH ROW EXECUTE FUNCTION fyyapik_guard_wallet_limit_change()")


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text("SELECT COUNT(*) FROM wallet_limit_changes")).scalar_one():
        raise RuntimeError("Refusing destructive downgrade: wallet limit audit history exists")
    if connection.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS fyyapik_wallet_limit_change_guard ON wallet_limit_changes")
        op.execute("DROP FUNCTION IF EXISTS fyyapik_guard_wallet_limit_change()")
    op.drop_index("ix_wallet_limit_changes_wallet_created", table_name="wallet_limit_changes")
    op.drop_table("wallet_limit_changes")
