"""Support audited relational student provisioning.

Revision ID: d60007fdad88
Revises: c0a1e36f1990
"""
from alembic import op
import sqlalchemy as sa

revision = "d60007fdad88"
down_revision = "c0a1e36f1990"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("students") as batch:
        batch.add_column(sa.Column("class_name", sa.String(length=80), nullable=False, server_default=""))
        batch.add_column(sa.Column("created_by_user_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key("fk_students_created_by_user", "users", ["created_by_user_id"], ["id"], ondelete="RESTRICT")


def downgrade():
    connection = op.get_bind()
    created = connection.execute(sa.text("SELECT COUNT(*) FROM students WHERE created_by_user_id IS NOT NULL OR class_name != ''")).scalar_one()
    if created:
        raise RuntimeError("Refusing downgrade: relational student provisioning data exists")
    with op.batch_alter_table("students") as batch:
        batch.drop_constraint("fk_students_created_by_user", type_="foreignkey")
        batch.drop_column("created_by_user_id")
        batch.drop_column("class_name")
