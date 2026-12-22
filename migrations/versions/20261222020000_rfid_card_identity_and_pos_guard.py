"""Add school-bound RFID card+PIN credentials and record cards on POS attempts.

Revision ID: 20261222020000
Revises: 20261222010000
"""
from alembic import op
import sqlalchemy as sa

revision = "20261222020000"
down_revision = "20261222010000"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rfid_cards",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("student_id", sa.String(length=36), nullable=False),
        sa.Column("uid_digest", sa.String(length=64), nullable=False),
        sa.Column("pin_hash", sa.String(length=255), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("failed_pin_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("issued_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('active', 'blocked', 'revoked')", name="ck_rfid_cards_status"),
        sa.CheckConstraint("failed_pin_attempts >= 0 AND failed_pin_attempts <= 5", name="ck_rfid_cards_failed_pin_attempts"),
        sa.ForeignKeyConstraint(["school_id", "student_id"], ["students.school_id", "students.id"], ondelete="RESTRICT", name="fk_rfid_cards_tenant_student"),
        sa.ForeignKeyConstraint(["issued_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("school_id", "id", name="uq_rfid_cards_school_id"),
        sa.UniqueConstraint("school_id", "uid_digest", name="uq_rfid_cards_school_uid_digest"),
    )
    op.create_index("ix_rfid_cards_school_student_status", "rfid_cards", ["school_id", "student_id", "status"])
    op.create_table(
        "rfid_card_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("school_id", sa.String(length=36), nullable=False),
        sa.Column("rfid_card_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("note", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["school_id", "rfid_card_id"], ["rfid_cards.school_id", "rfid_cards.id"], ondelete="RESTRICT", name="fk_rfid_card_events_tenant_card"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_rfid_card_events_card_created", "rfid_card_events", ["school_id", "rfid_card_id", "created_at"])

    with op.batch_alter_table("sales_transactions") as batch:
        batch.add_column(sa.Column("rfid_card_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key("fk_sales_tenant_rfid_card", "rfid_cards", ["school_id", "rfid_card_id"], ["school_id", "id"], ondelete="RESTRICT")
    with op.batch_alter_table("purchase_attempts") as batch:
        batch.add_column(sa.Column("rfid_card_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key("fk_purchase_attempts_tenant_rfid_card", "rfid_cards", ["school_id", "rfid_card_id"], ["school_id", "id"], ondelete="RESTRICT")


def downgrade():
    connection = op.get_bind()
    card_rows = connection.execute(sa.text("SELECT (SELECT COUNT(*) FROM rfid_card_events) + (SELECT COUNT(*) FROM rfid_cards)")).scalar_one()
    pos_rows = connection.execute(sa.text(
        "SELECT (SELECT COUNT(*) FROM sales_transactions WHERE rfid_card_id IS NOT NULL) + "
        "(SELECT COUNT(*) FROM purchase_attempts WHERE rfid_card_id IS NOT NULL)"
    )).scalar_one()
    if card_rows or pos_rows:
        raise RuntimeError("Refusing downgrade: RFID card/audit or RFID-linked POS data exists")
    with op.batch_alter_table("purchase_attempts") as batch:
        batch.drop_constraint("fk_purchase_attempts_tenant_rfid_card", type_="foreignkey")
        batch.drop_column("rfid_card_id")
    with op.batch_alter_table("sales_transactions") as batch:
        batch.drop_constraint("fk_sales_tenant_rfid_card", type_="foreignkey")
        batch.drop_column("rfid_card_id")
    op.drop_index("ix_rfid_card_events_card_created", table_name="rfid_card_events")
    op.drop_table("rfid_card_events")
    op.drop_index("ix_rfid_cards_school_student_status", table_name="rfid_cards")
    op.drop_table("rfid_cards")
