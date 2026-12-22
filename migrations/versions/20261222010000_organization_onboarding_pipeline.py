"""Create platform onboarding applications and append-only review events.

Revision ID: 20261222010000
Revises: d60007fdad88
"""
from alembic import op
import sqlalchemy as sa

revision = "20261222010000"
down_revision = "d60007fdad88"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "organization_applications",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_name", sa.String(length=180), nullable=False),
        sa.Column("contact_name", sa.String(length=180), nullable=False),
        sa.Column("contact_email", sa.String(length=254), nullable=False),
        sa.Column("contact_phone", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="submitted"),
        sa.Column("training_status", sa.String(length=24), nullable=False, server_default="not_started"),
        sa.Column("data_received", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("review_notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("organization_id", sa.String(length=36), nullable=True),
        sa.Column("reviewed_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('submitted', 'contacted', 'training', 'data_received', 'approved', 'rejected')", name="ck_organization_applications_status"),
        sa.CheckConstraint("training_status IN ('not_started', 'scheduled', 'completed')", name="ck_organization_applications_training_status"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_organization_applications_status_created", "organization_applications", ["status", "created_at"])
    op.create_index("ix_organization_applications_contact_email", "organization_applications", ["contact_email"])

    op.create_table(
        "organization_application_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("action", sa.String(length=40), nullable=False),
        sa.Column("from_status", sa.String(length=24), nullable=True),
        sa.Column("to_status", sa.String(length=24), nullable=True),
        sa.Column("from_training_status", sa.String(length=24), nullable=True),
        sa.Column("to_training_status", sa.String(length=24), nullable=True),
        sa.Column("from_data_received", sa.Boolean(), nullable=True),
        sa.Column("to_data_received", sa.Boolean(), nullable=True),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["organization_applications.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_organization_application_events_application", "organization_application_events", ["application_id", "created_at"])


def downgrade():
    connection = op.get_bind()
    has_data = connection.execute(sa.text(
        "SELECT (SELECT COUNT(*) FROM organization_application_events) + "
        "(SELECT COUNT(*) FROM organization_applications)"
    )).scalar_one()
    if has_data:
        raise RuntimeError("Refusing downgrade: organization onboarding/audit records exist")
    op.drop_index("ix_organization_application_events_application", table_name="organization_application_events")
    op.drop_table("organization_application_events")
    op.drop_index("ix_organization_applications_contact_email", table_name="organization_applications")
    op.drop_index("ix_organization_applications_status_created", table_name="organization_applications")
    op.drop_table("organization_applications")
