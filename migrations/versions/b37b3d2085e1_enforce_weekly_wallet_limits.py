"""Record and enforce weekly POS spending limits.

Revision ID: b37b3d2085e1
Revises: a121c4e88f90
"""
from alembic import op
import sqlalchemy as sa

revision = "b37b3d2085e1"
down_revision = "a121c4e88f90"
branch_labels = None
depends_on = None


_OLD_REASONS = "rejection_reason IS NULL OR rejection_reason IN ('insufficient_balance', 'daily_limit_exceeded', 'transaction_limit_exceeded', 'wallet_frozen', 'wallet_blocked', 'card_inactive', 'card_blocked', 'unauthorized_device', 'invalid_merchant', 'product_unavailable', 'insufficient_stock', 'network_error', 'other')"
_NEW_REASONS = "rejection_reason IS NULL OR rejection_reason IN ('insufficient_balance', 'daily_limit_exceeded', 'weekly_limit_exceeded', 'transaction_limit_exceeded', 'wallet_frozen', 'wallet_blocked', 'card_inactive', 'card_blocked', 'unauthorized_device', 'invalid_merchant', 'product_unavailable', 'insufficient_stock', 'network_error', 'other')"


def upgrade():
    with op.batch_alter_table("purchase_attempts") as batch:
        batch.add_column(sa.Column("weekly_remaining_minor", sa.BigInteger(), nullable=True))
        batch.drop_constraint("ck_purchase_attempts_reason", type_="check")
        batch.create_check_constraint("ck_purchase_attempts_reason", _NEW_REASONS)


def downgrade():
    connection = op.get_bind()
    count = connection.execute(sa.text("SELECT COUNT(*) FROM purchase_attempts WHERE rejection_reason = 'weekly_limit_exceeded'")).scalar_one()
    if count:
        raise RuntimeError("Refusing downgrade: weekly-limit rejection audit records exist")
    with op.batch_alter_table("purchase_attempts") as batch:
        batch.drop_constraint("ck_purchase_attempts_reason", type_="check")
        batch.create_check_constraint("ck_purchase_attempts_reason", _OLD_REASONS)
        batch.drop_column("weekly_remaining_minor")
