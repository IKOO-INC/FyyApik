"""Relational tenant, identity, wallet, and accounting schema for FyyApik.

The legacy Flask pages still use the explicitly documented JSON demo store.
These models are the foundation for the incremental PostgreSQL migration; do
not switch production traffic to them until the data migration is verified.
"""
from __future__ import annotations

from datetime import datetime, timezone
import uuid

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, UniqueConstraint, event, inspect, select
from sqlalchemy.orm import Session, validates


db = SQLAlchemy()


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def integer_units(value, *, minimum: int = 0) -> int:
    """Reject floats/decimal text rather than silently rounding money units."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("Monetary amounts must be exact integer currency units")
    if isinstance(value, int):
        amount = value
    elif isinstance(value, str) and value.strip().isdigit():
        amount = int(value.strip())
    else:
        raise ValueError("Monetary amounts must be exact integer currency units")
    if amount < minimum:
        raise ValueError(f"Monetary amount must be at least {minimum}")
    return amount


class TimestampMixin:
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class Organization(TimestampMixin, db.Model):
    __tablename__ = "organizations"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    name = db.Column(db.String(180), nullable=False)
    slug = db.Column(db.String(80), nullable=False, unique=True)
    status = db.Column(db.String(20), nullable=False, default="active")

    schools = db.relationship("School", back_populates="organization", lazy="select")

    __table_args__ = (CheckConstraint("status IN ('active', 'suspended')", name="ck_organizations_status"),)


class OrganizationApplication(TimestampMixin, db.Model):
    """Public partnership intake, reviewed by the FyyApik platform team."""
    __tablename__ = "organization_applications"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    organization_name = db.Column(db.String(180), nullable=False)
    contact_name = db.Column(db.String(180), nullable=False)
    contact_email = db.Column(db.String(254), nullable=False)
    contact_phone = db.Column(db.String(40), nullable=False, default="")
    message = db.Column(db.Text, nullable=False, default="")
    status = db.Column(db.String(24), nullable=False, default="submitted")
    training_status = db.Column(db.String(24), nullable=False, default="not_started")
    data_received = db.Column(db.Boolean, nullable=False, default=False)
    review_notes = db.Column(db.Text, nullable=False, default="")
    organization_id = db.Column(db.String(36), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True)
    reviewed_by_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)

    organization = db.relationship("Organization")
    reviewed_by = db.relationship("User", foreign_keys=[reviewed_by_user_id])
    events = db.relationship("OrganizationApplicationEvent", back_populates="application", order_by="OrganizationApplicationEvent.created_at", lazy="select")

    __table_args__ = (
        CheckConstraint("status IN ('submitted', 'contacted', 'training', 'data_received', 'approved', 'rejected')", name="ck_organization_applications_status"),
        CheckConstraint("training_status IN ('not_started', 'scheduled', 'completed')", name="ck_organization_applications_training_status"),
        Index("ix_organization_applications_status_created", "status", "created_at"),
        Index("ix_organization_applications_contact_email", "contact_email"),
    )


class OrganizationApplicationEvent(db.Model):
    """Append-only review trail for platform onboarding actions."""
    __tablename__ = "organization_application_events"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    application_id = db.Column(db.String(36), ForeignKey("organization_applications.id", ondelete="RESTRICT"), nullable=False)
    actor_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    action = db.Column(db.String(40), nullable=False)
    from_status = db.Column(db.String(24), nullable=True)
    to_status = db.Column(db.String(24), nullable=True)
    from_training_status = db.Column(db.String(24), nullable=True)
    to_training_status = db.Column(db.String(24), nullable=True)
    from_data_received = db.Column(db.Boolean, nullable=True)
    to_data_received = db.Column(db.Boolean, nullable=True)
    note = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    application = db.relationship("OrganizationApplication", back_populates="events")
    actor = db.relationship("User", foreign_keys=[actor_user_id])

    __table_args__ = (Index("ix_organization_application_events_application", "application_id", "created_at"),)


class School(TimestampMixin, db.Model):
    __tablename__ = "schools"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    organization_id = db.Column(db.String(36), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True)
    name = db.Column(db.String(180), nullable=False)
    slug = db.Column(db.String(80), nullable=False, unique=True)
    timezone = db.Column(db.String(64), nullable=False, default="Asia/Jakarta")
    currency = db.Column(db.String(3), nullable=False, default="IDR")
    status = db.Column(db.String(20), nullable=False, default="active")

    organization = db.relationship("Organization", back_populates="schools")
    memberships = db.relationship("SchoolMembership", back_populates="school", lazy="select")

    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended', 'pending')", name="ck_schools_status"),
        CheckConstraint("length(currency) = 3", name="ck_schools_currency_length"),
        UniqueConstraint("organization_id", "id", name="uq_schools_organization_id"),
        Index("ix_schools_organization_id", "organization_id"),
    )


class User(TimestampMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    email = db.Column(db.String(254), nullable=False, unique=True)
    full_name = db.Column(db.String(180), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")
    session_version = db.Column(db.Integer, nullable=False, default=0)

    school_memberships = db.relationship("SchoolMembership", back_populates="user", lazy="select")
    organization_memberships = db.relationship("OrganizationMembership", back_populates="user", lazy="select")

    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended', 'invited')", name="ck_users_status"),
        CheckConstraint("session_version >= 0", name="ck_users_session_version_nonnegative"),
    )


class SchoolMembership(TimestampMixin, db.Model):
    __tablename__ = "school_memberships"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False)
    user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    role_key = db.Column(db.String(64), ForeignKey("roles.code", ondelete="RESTRICT", name="fk_school_memberships_role"), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")

    school = db.relationship("School", back_populates="memberships")
    user = db.relationship("User", back_populates="school_memberships")
    permission_grants = db.relationship("MembershipPermission", back_populates="membership", cascade="all, delete-orphan")

    __table_args__ = (
        UniqueConstraint("school_id", "user_id", name="uq_school_memberships_school_user"),
        UniqueConstraint("school_id", "id", name="uq_school_memberships_school_id"),
        CheckConstraint("status IN ('active', 'suspended', 'invited')", name="ck_school_memberships_status"),
        Index("ix_school_memberships_user_status", "user_id", "status"),
    )


class OrganizationMembership(TimestampMixin, db.Model):
    __tablename__ = "organization_memberships"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    organization_id = db.Column(db.String(36), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=False)
    user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    role_key = db.Column(db.String(64), ForeignKey("roles.code", ondelete="RESTRICT", name="fk_organization_memberships_role"), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")

    organization = db.relationship("Organization")
    user = db.relationship("User", back_populates="organization_memberships")

    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_organization_memberships_org_user"),
        CheckConstraint("status IN ('active', 'suspended', 'invited')", name="ck_organization_memberships_status"),
    )


class PlatformRoleAssignment(TimestampMixin, db.Model):
    __tablename__ = "platform_role_assignments"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    role_key = db.Column(db.String(80), ForeignKey("roles.code", ondelete="RESTRICT"), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")

    __table_args__ = (
        UniqueConstraint("user_id", "role_key", name="uq_platform_role_assignments_user_role"),
        CheckConstraint("status IN ('active', 'suspended')", name="ck_platform_role_assignments_status"),
    )


class Permission(TimestampMixin, db.Model):
    __tablename__ = "permissions"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    code = db.Column(db.String(120), nullable=False, unique=True)
    description = db.Column(db.String(255), nullable=False, default="")


class Role(TimestampMixin, db.Model):
    __tablename__ = "roles"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    code = db.Column(db.String(80), nullable=False, unique=True)
    name = db.Column(db.String(120), nullable=False)
    scope = db.Column(db.String(20), nullable=False, default="global")
    school_id = db.Column(db.String(36), ForeignKey("schools.id", ondelete="RESTRICT"), nullable=True)
    organization_id = db.Column(db.String(36), ForeignKey("organizations.id", ondelete="RESTRICT"), nullable=True)
    is_system = db.Column(db.Boolean, nullable=False, default=False)

    role_permissions = db.relationship("RolePermission", back_populates="role", cascade="all, delete-orphan")

    __table_args__ = (
        CheckConstraint("scope IN ('global', 'school', 'organization', 'platform')", name="ck_roles_scope"),
        CheckConstraint("(scope IN ('global', 'platform') AND school_id IS NULL AND organization_id IS NULL) OR (scope = 'school' AND school_id IS NOT NULL AND organization_id IS NULL) OR (scope = 'organization' AND organization_id IS NOT NULL AND school_id IS NULL)", name="ck_roles_scope_tenant"),
        Index("ix_roles_school", "school_id", "scope"),
        Index("ix_roles_organization", "organization_id", "scope"),
    )


class RolePermission(db.Model):
    __tablename__ = "role_permissions"

    role_id = db.Column(db.String(36), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)
    permission_id = db.Column(db.String(36), ForeignKey("permissions.id", ondelete="RESTRICT"), primary_key=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    role = db.relationship("Role", back_populates="role_permissions")
    permission = db.relationship("Permission")


class MembershipPermission(db.Model):
    __tablename__ = "membership_permissions"

    membership_id = db.Column(db.String(36), primary_key=True)
    permission_id = db.Column(db.String(36), ForeignKey("permissions.id", ondelete="RESTRICT"), primary_key=True)
    school_id = db.Column(db.String(36), nullable=False)
    granted = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    membership = db.relationship("SchoolMembership", back_populates="permission_grants")
    permission = db.relationship("Permission")

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "membership_id"], ["school_memberships.school_id", "school_memberships.id"], ondelete="CASCADE", name="fk_membership_permissions_tenant_membership"),
        Index("ix_membership_permissions_school", "school_id"),
    )


class Student(TimestampMixin, db.Model):
    __tablename__ = "students"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False)
    student_number = db.Column(db.String(64), nullable=False)
    national_student_number = db.Column(db.String(64), nullable=True)
    full_name = db.Column(db.String(180), nullable=False)
    class_name = db.Column(db.String(80), nullable=False, default="")
    created_by_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="active")

    school = db.relationship("School")
    wallet = db.relationship("Wallet", back_populates="student", uselist=False, lazy="select")

    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_students_school_id"),
        UniqueConstraint("school_id", "student_number", name="uq_students_school_number"),
        CheckConstraint("status IN ('applicant', 'active', 'leave', 'transferred', 'graduated', 'withdrawn', 'archived')", name="ck_students_status"),
        Index("ix_students_school_name", "school_id", "full_name"),
    )


class RFIDCard(TimestampMixin, db.Model):
    """School-scoped card credential; only a keyed digest of the card UID is stored."""
    __tablename__ = "rfid_cards"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    student_id = db.Column(db.String(36), nullable=False)
    uid_digest = db.Column(db.String(64), nullable=False)
    pin_hash = db.Column(db.String(255), nullable=False)
    label = db.Column(db.String(100), nullable=False, default="")
    status = db.Column(db.String(20), nullable=False, default="active")
    failed_pin_attempts = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime(timezone=True), nullable=True)
    issued_by_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    last_used_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "student_id"], ["students.school_id", "students.id"], ondelete="RESTRICT", name="fk_rfid_cards_tenant_student"),
        UniqueConstraint("school_id", "id", name="uq_rfid_cards_school_id"),
        UniqueConstraint("school_id", "uid_digest", name="uq_rfid_cards_school_uid_digest"),
        CheckConstraint("status IN ('active', 'blocked', 'revoked')", name="ck_rfid_cards_status"),
        CheckConstraint("failed_pin_attempts >= 0 AND failed_pin_attempts <= 5", name="ck_rfid_cards_failed_pin_attempts"),
        Index("ix_rfid_cards_school_student_status", "school_id", "student_id", "status"),
    )


class RFIDCardEvent(db.Model):
    """Append-only card issuance, security, and lifecycle events without raw UIDs."""
    __tablename__ = "rfid_card_events"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    rfid_card_id = db.Column(db.String(36), nullable=False)
    actor_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    action = db.Column(db.String(32), nullable=False)
    note = db.Column(db.String(255), nullable=False, default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "rfid_card_id"], ["rfid_cards.school_id", "rfid_cards.id"], ondelete="RESTRICT", name="fk_rfid_card_events_tenant_card"),
        Index("ix_rfid_card_events_card_created", "school_id", "rfid_card_id", "created_at"),
    )


class StudentAccount(TimestampMixin, db.Model):
    """Explicit user-to-student association for student and guardian portal access."""
    __tablename__ = "student_accounts"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    student_id = db.Column(db.String(36), nullable=False)
    user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    relationship = db.Column(db.String(24), nullable=False, default="student")
    status = db.Column(db.String(20), nullable=False, default="active")

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "student_id"], ["students.school_id", "students.id"], ondelete="RESTRICT", name="fk_student_accounts_tenant_student"),
        UniqueConstraint("school_id", "student_id", "user_id", name="uq_student_accounts_student_user"),
        CheckConstraint("relationship IN ('student', 'guardian', 'parent')", name="ck_student_accounts_relationship"),
        CheckConstraint("status IN ('active', 'suspended')", name="ck_student_accounts_status"),
        Index("ix_student_accounts_user_school", "user_id", "school_id", "status"),
    )


class Wallet(TimestampMixin, db.Model):
    __tablename__ = "wallets"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    student_id = db.Column(db.String(36), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="IDR")
    balance_minor = db.Column(db.BigInteger, nullable=False, default=0)
    status = db.Column(db.String(20), nullable=False, default="active")
    daily_limit_minor = db.Column(db.BigInteger, nullable=False, default=0)
    weekly_limit_minor = db.Column(db.BigInteger, nullable=False, default=0)
    per_transaction_limit_minor = db.Column(db.BigInteger, nullable=False, default=0)

    student = db.relationship("Student", back_populates="wallet")

    @validates("balance_minor", "daily_limit_minor", "weekly_limit_minor", "per_transaction_limit_minor")
    def validate_wallet_units(self, key, value):
        return integer_units(value, minimum=0)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "student_id"], ["students.school_id", "students.id"], ondelete="RESTRICT", name="fk_wallets_tenant_student"),
        UniqueConstraint("school_id", "id", name="uq_wallets_school_id"),
        UniqueConstraint("school_id", "student_id", name="uq_wallets_school_student"),
        CheckConstraint("balance_minor >= 0", name="ck_wallets_balance_nonnegative"),
        CheckConstraint("daily_limit_minor >= 0 AND weekly_limit_minor >= 0 AND per_transaction_limit_minor >= 0", name="ck_wallets_limits_nonnegative"),
        CheckConstraint("status IN ('active', 'frozen', 'suspended', 'blocked', 'closed')", name="ck_wallets_status"),
        CheckConstraint("length(currency) = 3", name="ck_wallets_currency_length"),
    )


class WalletLimitChange(db.Model):
    """Immutable audit trail for school-authorized wallet spending limit changes."""
    __tablename__ = "wallet_limit_changes"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    wallet_id = db.Column(db.String(36), nullable=False)
    student_id = db.Column(db.String(36), nullable=False)
    actor_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    previous_daily_limit_minor = db.Column(db.BigInteger, nullable=False)
    new_daily_limit_minor = db.Column(db.BigInteger, nullable=False)
    previous_weekly_limit_minor = db.Column(db.BigInteger, nullable=False)
    new_weekly_limit_minor = db.Column(db.BigInteger, nullable=False)
    previous_per_transaction_limit_minor = db.Column(db.BigInteger, nullable=False)
    new_per_transaction_limit_minor = db.Column(db.BigInteger, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "wallet_id"], ["wallets.school_id", "wallets.id"], ondelete="RESTRICT", name="fk_wallet_limit_changes_tenant_wallet"),
        ForeignKeyConstraint(["school_id", "student_id"], ["students.school_id", "students.id"], ondelete="RESTRICT", name="fk_wallet_limit_changes_tenant_student"),
        CheckConstraint("previous_daily_limit_minor >= 0 AND new_daily_limit_minor >= 0 AND previous_weekly_limit_minor >= 0 AND new_weekly_limit_minor >= 0 AND previous_per_transaction_limit_minor >= 0 AND new_per_transaction_limit_minor >= 0", name="ck_wallet_limit_changes_nonnegative"),
        Index("ix_wallet_limit_changes_wallet_created", "school_id", "wallet_id", "created_at"),
    )


class LedgerAccount(TimestampMixin, db.Model):
    __tablename__ = "ledger_accounts"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False)
    code = db.Column(db.String(32), nullable=False)
    name = db.Column(db.String(160), nullable=False)
    account_type = db.Column(db.String(24), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="IDR")
    is_system = db.Column(db.Boolean, nullable=False, default=False)

    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_ledger_accounts_school_id"),
        UniqueConstraint("school_id", "code", name="uq_ledger_accounts_school_code"),
        CheckConstraint("account_type IN ('asset', 'liability', 'equity', 'revenue', 'expense')", name="ck_ledger_accounts_type"),
    )


class JournalEntry(TimestampMixin, db.Model):
    __tablename__ = "journal_entries"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), ForeignKey("schools.id", ondelete="RESTRICT"), nullable=False)
    reference = db.Column(db.String(80), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="draft")
    description = db.Column(db.String(255), nullable=False)
    created_by = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    posted_at = db.Column(db.DateTime(timezone=True), nullable=True)

    lines = db.relationship("JournalLine", back_populates="journal", cascade="all, delete-orphan", lazy="select")

    __table_args__ = (
        UniqueConstraint("school_id", "id", name="uq_journal_entries_school_id"),
        UniqueConstraint("school_id", "reference", name="uq_journal_entries_school_reference"),
        CheckConstraint("status IN ('draft', 'approved', 'posted', 'reversed')", name="ck_journal_entries_status"),
        Index("ix_journal_entries_school_posted", "school_id", "posted_at"),
    )


class JournalLine(db.Model):
    __tablename__ = "journal_lines"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    journal_entry_id = db.Column(db.String(36), nullable=False)
    account_id = db.Column(db.String(36), nullable=False)
    debit_minor = db.Column(db.BigInteger, nullable=False, default=0)
    credit_minor = db.Column(db.BigInteger, nullable=False, default=0)
    memo = db.Column(db.String(255), nullable=False, default="")

    journal = db.relationship("JournalEntry", back_populates="lines")
    account = db.relationship("LedgerAccount", overlaps="journal,lines")

    @validates("debit_minor", "credit_minor")
    def validate_journal_units(self, key, value):
        return integer_units(value, minimum=0)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "journal_entry_id"], ["journal_entries.school_id", "journal_entries.id"], ondelete="RESTRICT", name="fk_journal_lines_tenant_entry"),
        ForeignKeyConstraint(["school_id", "account_id"], ["ledger_accounts.school_id", "ledger_accounts.id"], ondelete="RESTRICT", name="fk_journal_lines_tenant_account"),
        CheckConstraint("debit_minor >= 0 AND credit_minor >= 0", name="ck_journal_lines_nonnegative"),
        CheckConstraint("(debit_minor > 0 AND credit_minor = 0) OR (credit_minor > 0 AND debit_minor = 0)", name="ck_journal_lines_one_side"),
        Index("ix_journal_lines_school_account", "school_id", "account_id"),
    )


class WalletTransaction(TimestampMixin, db.Model):
    __tablename__ = "wallet_transactions"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    wallet_id = db.Column(db.String(36), nullable=False)
    journal_entry_id = db.Column(db.String(36), nullable=True)
    reference = db.Column(db.String(80), nullable=False)
    idempotency_key = db.Column(db.String(120), nullable=True)
    kind = db.Column(db.String(24), nullable=False)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    balance_before_minor = db.Column(db.BigInteger, nullable=False)
    balance_after_minor = db.Column(db.BigInteger, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="posted")
    source = db.Column(db.String(40), nullable=False, default="web")
    actor_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)

    wallet = db.relationship("Wallet")
    journal_entry = db.relationship("JournalEntry", overlaps="wallet")

    @validates("amount_minor")
    def validate_transaction_amount(self, key, value):
        return integer_units(value, minimum=1)

    @validates("balance_before_minor", "balance_after_minor")
    def validate_transaction_balances(self, key, value):
        return integer_units(value, minimum=0)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "wallet_id"], ["wallets.school_id", "wallets.id"], ondelete="RESTRICT", name="fk_wallet_transactions_tenant_wallet"),
        ForeignKeyConstraint(["school_id", "journal_entry_id"], ["journal_entries.school_id", "journal_entries.id"], ondelete="RESTRICT", name="fk_wallet_transactions_tenant_journal"),
        UniqueConstraint("school_id", "id", name="uq_wallet_transactions_school_id"),
        UniqueConstraint("school_id", "reference", name="uq_wallet_transactions_school_reference"),
        UniqueConstraint("school_id", "idempotency_key", name="uq_wallet_transactions_school_idempotency"),
        CheckConstraint("amount_minor > 0", name="ck_wallet_transactions_amount_positive"),
        CheckConstraint("balance_before_minor >= 0 AND balance_after_minor >= 0", name="ck_wallet_transactions_balances_nonnegative"),
        CheckConstraint("kind IN ('topup', 'purchase', 'refund', 'adjustment', 'reversal')", name="ck_wallet_transactions_kind"),
        CheckConstraint("status IN ('pending', 'posted', 'rejected', 'reversed')", name="ck_wallet_transactions_status"),
        Index("ix_wallet_transactions_school_wallet_created", "school_id", "wallet_id", "created_at"),
    )


class TopUpRequest(TimestampMixin, db.Model):
    __tablename__ = "topup_requests"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    student_id = db.Column(db.String(36), nullable=False)
    wallet_transaction_id = db.Column(db.String(36), nullable=True)
    reference = db.Column(db.String(80), nullable=False)
    idempotency_key = db.Column(db.String(120), nullable=True)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="pending")
    requested_by = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    resolved_by = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "student_id"], ["students.school_id", "students.id"], ondelete="RESTRICT", name="fk_topup_requests_tenant_student"),
        ForeignKeyConstraint(["school_id", "wallet_transaction_id"], ["wallet_transactions.school_id", "wallet_transactions.id"], ondelete="RESTRICT", name="fk_topup_requests_tenant_transaction"),
        UniqueConstraint("school_id", "idempotency_key", name="uq_topup_requests_school_idempotency"),
        UniqueConstraint("school_id", "reference", name="uq_topup_requests_school_reference"),
        CheckConstraint("amount_minor > 0", name="ck_topup_requests_amount_positive"),
        CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="ck_topup_requests_status"),
        Index("ix_topup_requests_school_status_created", "school_id", "status", "created_at"),
    )

    @validates("amount_minor")
    def validate_positive_amount(self, key, value):
        return integer_units(value, minimum=1)


class BusinessUnit(TimestampMixin, db.Model):
    """A foundation-owned merchant operating for students at one institution."""
    __tablename__ = "business_units"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    organization_id = db.Column(db.String(36), nullable=False)
    school_id = db.Column(db.String(36), nullable=False)
    name = db.Column(db.String(180), nullable=False)
    slug = db.Column(db.String(80), nullable=False)
    category = db.Column(db.String(64), nullable=False, default="canteen")
    pos_mode = db.Column(db.String(20), nullable=False, default="canteen")
    status = db.Column(db.String(20), nullable=False, default="active")

    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "school_id"], ["schools.organization_id", "schools.id"], ondelete="RESTRICT", name="fk_business_units_tenant_school"),
        UniqueConstraint("school_id", "id", name="uq_business_units_school_id"),
        UniqueConstraint("school_id", "slug", name="uq_business_units_school_slug"),
        CheckConstraint("pos_mode IN ('retail', 'canteen')", name="ck_business_units_pos_mode"),
        CheckConstraint("status IN ('active', 'inactive', 'suspended')", name="ck_business_units_status"),
        Index("ix_business_units_org_status", "organization_id", "status"),
    )


class BusinessUnitMembership(TimestampMixin, db.Model):
    __tablename__ = "business_unit_memberships"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    role = db.Column(db.String(24), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="active")

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], ondelete="RESTRICT", name="fk_bumm_memberships_tenant_unit"),
        UniqueConstraint("school_id", "business_unit_id", "user_id", name="uq_bumm_memberships_unit_user"),
        CheckConstraint("role IN ('admin', 'manager', 'cashier', 'inventory_staff')", name="ck_bumm_memberships_role"),
        CheckConstraint("status IN ('active', 'suspended')", name="ck_bumm_memberships_status"),
        Index("ix_bumm_memberships_user_school", "user_id", "school_id", "status"),
    )


class Product(TimestampMixin, db.Model):
    __tablename__ = "products"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    sku = db.Column(db.String(64), nullable=False)
    barcode = db.Column(db.String(96), nullable=True)
    name = db.Column(db.String(180), nullable=False)
    unit_price_minor = db.Column(db.BigInteger, nullable=False)
    stock_quantity = db.Column(db.BigInteger, nullable=False, default=0)
    status = db.Column(db.String(20), nullable=False, default="active")

    @validates("unit_price_minor")
    def validate_product_price(self, key, value):
        return integer_units(value, minimum=1)

    @validates("stock_quantity")
    def validate_product_stock(self, key, value):
        return integer_units(value, minimum=0)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], ondelete="RESTRICT", name="fk_products_tenant_unit"),
        UniqueConstraint("school_id", "business_unit_id", "id", name="uq_products_tenant_unit_id"),
        UniqueConstraint("school_id", "business_unit_id", "sku", name="uq_products_unit_sku"),
        UniqueConstraint("school_id", "business_unit_id", "barcode", name="uq_products_unit_barcode"),
        CheckConstraint("unit_price_minor > 0 AND stock_quantity >= 0", name="ck_products_price_stock"),
        CheckConstraint("status IN ('active', 'inactive')", name="ck_products_status"),
        Index("ix_products_unit_name", "school_id", "business_unit_id", "name"),
    )


class SalesTransaction(TimestampMixin, db.Model):
    __tablename__ = "sales_transactions"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    wallet_id = db.Column(db.String(36), nullable=False)
    wallet_transaction_id = db.Column(db.String(36), nullable=False)
    reference = db.Column(db.String(80), nullable=False)
    idempotency_key = db.Column(db.String(120), nullable=False)
    pos_mode = db.Column(db.String(20), nullable=False)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    cashier_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    rfid_card_id = db.Column(db.String(36), nullable=True)
    status = db.Column(db.String(20), nullable=False, default="posted")

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], ondelete="RESTRICT", name="fk_sales_tenant_unit"),
        ForeignKeyConstraint(["school_id", "wallet_id"], ["wallets.school_id", "wallets.id"], ondelete="RESTRICT", name="fk_sales_tenant_wallet"),
        ForeignKeyConstraint(["school_id", "wallet_transaction_id"], ["wallet_transactions.school_id", "wallet_transactions.id"], ondelete="RESTRICT", name="fk_sales_tenant_wallet_transaction"),
        ForeignKeyConstraint(["school_id", "rfid_card_id"], ["rfid_cards.school_id", "rfid_cards.id"], ondelete="RESTRICT", name="fk_sales_tenant_rfid_card"),
        UniqueConstraint("school_id", "id", name="uq_sales_school_id"),
        UniqueConstraint("school_id", "business_unit_id", "reference", name="uq_sales_unit_reference"),
        UniqueConstraint("school_id", "business_unit_id", "idempotency_key", name="uq_sales_unit_idempotency"),
        CheckConstraint("pos_mode IN ('retail', 'canteen')", name="ck_sales_pos_mode"),
        CheckConstraint("amount_minor > 0", name="ck_sales_amount_positive"),
        CheckConstraint("status IN ('posted', 'reversed')", name="ck_sales_status"),
        Index("ix_sales_unit_created", "school_id", "business_unit_id", "created_at"),
    )


class SalesItem(db.Model):
    __tablename__ = "sales_items"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    sales_transaction_id = db.Column(db.String(36), nullable=False)
    product_id = db.Column(db.String(36), nullable=False)
    quantity = db.Column(db.BigInteger, nullable=False)
    unit_price_minor = db.Column(db.BigInteger, nullable=False)
    subtotal_minor = db.Column(db.BigInteger, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], ondelete="RESTRICT", name="fk_sales_items_tenant_sale"),
        ForeignKeyConstraint(["school_id", "business_unit_id", "product_id"], ["products.school_id", "products.business_unit_id", "products.id"], ondelete="RESTRICT", name="fk_sales_items_tenant_product"),
        CheckConstraint("quantity > 0 AND unit_price_minor > 0 AND subtotal_minor = quantity * unit_price_minor", name="ck_sales_items_amounts"),
        Index("ix_sales_items_sale", "school_id", "sales_transaction_id"),
    )


class SaleRefund(db.Model):
    """Immutable full refund event; source POS sale and original journal are untouched."""
    __tablename__ = "sale_refunds"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    sales_transaction_id = db.Column(db.String(36), nullable=False)
    wallet_transaction_id = db.Column(db.String(36), nullable=False)
    journal_entry_id = db.Column(db.String(36), nullable=False)
    reference = db.Column(db.String(80), nullable=False)
    idempotency_key = db.Column(db.String(120), nullable=False)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    reason = db.Column(db.String(255), nullable=False)
    processed_by = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], ondelete="RESTRICT", name="fk_sale_refunds_tenant_unit"),
        ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], ondelete="RESTRICT", name="fk_sale_refunds_tenant_sale"),
        ForeignKeyConstraint(["school_id", "wallet_transaction_id"], ["wallet_transactions.school_id", "wallet_transactions.id"], ondelete="RESTRICT", name="fk_sale_refunds_tenant_wallet_transaction"),
        ForeignKeyConstraint(["school_id", "journal_entry_id"], ["journal_entries.school_id", "journal_entries.id"], ondelete="RESTRICT", name="fk_sale_refunds_tenant_journal"),
        UniqueConstraint("school_id", "business_unit_id", "sales_transaction_id", name="uq_sale_refunds_sale_once"),
        UniqueConstraint("school_id", "idempotency_key", name="uq_sale_refunds_idempotency"),
        UniqueConstraint("school_id", "reference", name="uq_sale_refunds_reference"),
        CheckConstraint("amount_minor > 0", name="ck_sale_refunds_amount_positive"),
        Index("ix_sale_refunds_unit_created", "school_id", "business_unit_id", "created_at"),
    )


class InventoryMovement(TimestampMixin, db.Model):
    __tablename__ = "inventory_movements"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    product_id = db.Column(db.String(36), nullable=False)
    sales_transaction_id = db.Column(db.String(36), nullable=True)
    quantity_delta = db.Column(db.BigInteger, nullable=False)
    reason = db.Column(db.String(32), nullable=False)
    actor_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "business_unit_id", "product_id"], ["products.school_id", "products.business_unit_id", "products.id"], ondelete="RESTRICT", name="fk_inventory_tenant_product"),
        ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], ondelete="RESTRICT", name="fk_inventory_tenant_sale"),
        CheckConstraint("quantity_delta != 0", name="ck_inventory_movement_nonzero"),
        CheckConstraint("reason IN ('sale', 'restock', 'adjustment', 'return')", name="ck_inventory_movement_reason"),
        Index("ix_inventory_product_created", "school_id", "product_id", "created_at"),
    )


class SettlementRequest(TimestampMixin, db.Model):
    __tablename__ = "settlement_requests"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    journal_entry_id = db.Column(db.String(36), nullable=True)
    reference = db.Column(db.String(80), nullable=False)
    idempotency_key = db.Column(db.String(120), nullable=False)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="submitted")
    requested_by = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    reviewed_by = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    decision_note = db.Column(db.String(255), nullable=False, default="")
    payment_reference = db.Column(db.String(120), nullable=True)
    paid_by = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    paid_at = db.Column(db.DateTime(timezone=True), nullable=True)

    @validates("amount_minor")
    def validate_settlement_amount(self, key, value):
        return integer_units(value, minimum=1)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], ondelete="RESTRICT", name="fk_settlement_requests_tenant_unit"),
        ForeignKeyConstraint(["school_id", "journal_entry_id"], ["journal_entries.school_id", "journal_entries.id"], ondelete="RESTRICT", name="fk_settlement_requests_tenant_journal"),
        UniqueConstraint("school_id", "business_unit_id", "idempotency_key", name="uq_settlement_requests_idempotency"),
        UniqueConstraint("school_id", "business_unit_id", "reference", name="uq_settlement_requests_reference"),
        UniqueConstraint("school_id", "id", name="uq_settlement_requests_school_id"),
        CheckConstraint("amount_minor > 0", name="ck_settlement_requests_amount_positive"),
        CheckConstraint("status IN ('submitted', 'approved', 'rejected', 'paid')", name="ck_settlement_requests_status"),
        Index("ix_settlement_requests_unit_status", "school_id", "business_unit_id", "status", "created_at"),
    )


class PurchaseAttempt(TimestampMixin, db.Model):
    """Audit record for authorized POS attempts and rejections; never a ledger."""
    __tablename__ = "purchase_attempts"

    id = db.Column(db.String(36), primary_key=True, default=new_id)
    school_id = db.Column(db.String(36), nullable=False)
    business_unit_id = db.Column(db.String(36), nullable=False)
    wallet_id = db.Column(db.String(36), nullable=True)
    sales_transaction_id = db.Column(db.String(36), nullable=True)
    idempotency_key = db.Column(db.String(120), nullable=False)
    request_fingerprint = db.Column(db.String(64), nullable=False)
    pos_mode = db.Column(db.String(20), nullable=False)
    amount_minor = db.Column(db.BigInteger, nullable=False)
    status = db.Column(db.String(20), nullable=False)
    rejection_reason = db.Column(db.String(40), nullable=True)
    wallet_balance_minor = db.Column(db.BigInteger, nullable=True)
    daily_remaining_minor = db.Column(db.BigInteger, nullable=True)
    weekly_remaining_minor = db.Column(db.BigInteger, nullable=True)
    cashier_user_id = db.Column(db.String(36), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    rfid_card_id = db.Column(db.String(36), nullable=True)
    device_reference = db.Column(db.String(120), nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "business_unit_id"], ["business_units.school_id", "business_units.id"], ondelete="RESTRICT", name="fk_purchase_attempts_tenant_unit"),
        ForeignKeyConstraint(["school_id", "rfid_card_id"], ["rfid_cards.school_id", "rfid_cards.id"], ondelete="RESTRICT", name="fk_purchase_attempts_tenant_rfid_card"),
        ForeignKeyConstraint(["school_id", "wallet_id"], ["wallets.school_id", "wallets.id"], ondelete="RESTRICT", name="fk_purchase_attempts_tenant_wallet"),
        ForeignKeyConstraint(["school_id", "sales_transaction_id"], ["sales_transactions.school_id", "sales_transactions.id"], ondelete="RESTRICT", name="fk_purchase_attempts_tenant_sale"),
        UniqueConstraint("school_id", "business_unit_id", "idempotency_key", name="uq_purchase_attempts_unit_idempotency"),
        CheckConstraint("pos_mode IN ('retail', 'canteen')", name="ck_purchase_attempts_pos_mode"),
        CheckConstraint("amount_minor >= 0", name="ck_purchase_attempts_amount_nonnegative"),
        CheckConstraint("status IN ('authorized', 'rejected')", name="ck_purchase_attempts_status"),
        CheckConstraint("rejection_reason IS NULL OR rejection_reason IN ('insufficient_balance', 'daily_limit_exceeded', 'weekly_limit_exceeded', 'transaction_limit_exceeded', 'wallet_frozen', 'wallet_blocked', 'card_inactive', 'card_blocked', 'unauthorized_device', 'invalid_merchant', 'product_unavailable', 'insufficient_stock', 'network_error', 'other')", name="ck_purchase_attempts_reason"),
        Index("ix_purchase_attempts_unit_status_created", "school_id", "business_unit_id", "status", "created_at"),
        Index("ix_purchase_attempts_wallet_created", "school_id", "wallet_id", "created_at"),
    )


# Application-layer invariant for SQLite/test databases and immediate feedback.
# PostgreSQL additionally installs deferred constraint triggers in a migration,
# so direct SQL cannot commit an unbalanced posted journal.
@event.listens_for(Session, "before_flush")
def _validate_posted_journal_invariants(session, _flush_context, _instances):
    transitioning = set()
    journal_candidates = set(session.new).union(session.dirty)
    for journal in journal_candidates:
        if not isinstance(journal, JournalEntry) or journal.status != "posted":
            continue
        state = inspect(journal)
        prior_statuses = state.attrs.status.history.deleted
        if state.persistent and prior_statuses and prior_statuses[0] == "posted":
            raise ValueError("Posted journal entries are immutable; create a reversal instead")
        transitioning.add((journal.school_id, journal.id))
        if journal.id is None:
            raise ValueError("A posted journal entry must have an identifier")
        with session.no_autoflush:
            existing_lines = session.execute(
                select(JournalLine).where(
                    JournalLine.school_id == journal.school_id,
                    JournalLine.journal_entry_id == journal.id,
                )
            ).scalars().all()
        pending_lines = [
            line for line in session.new
            if isinstance(line, JournalLine)
            and line.school_id == journal.school_id
            and (line.journal_entry_id == journal.id or line.journal is journal)
        ]
        pending_ids = {id(line) for line in pending_lines}
        lines = [line for line in existing_lines if id(line) not in pending_ids] + pending_lines
        debit_total = sum(int(line.debit_minor or 0) for line in lines)
        credit_total = sum(int(line.credit_minor or 0) for line in lines)
        if len(lines) < 2 or debit_total <= 0 or debit_total != credit_total:
            raise ValueError("A posted journal requires at least two lines with equal, non-zero debits and credits")

    changed_lines = set(session.new).union(session.dirty).union(session.deleted)
    for line in changed_lines:
        if not isinstance(line, JournalLine):
            continue
        journal_id = line.journal_entry_id or (line.journal.id if line.journal else None)
        if not journal_id or (line.school_id, journal_id) in transitioning:
            continue
        with session.no_autoflush:
            parent = session.execute(
                select(JournalEntry).where(
                    JournalEntry.school_id == line.school_id,
                    JournalEntry.id == journal_id,
                )
            ).scalar_one_or_none()
        if parent and parent.status == "posted":
            raise ValueError("Lines belonging to posted journal entries are immutable")

    for transaction in set(session.dirty).union(session.deleted):
        if not isinstance(transaction, WalletTransaction):
            continue
        if transaction in session.deleted:
            raise ValueError("Wallet transaction history cannot be deleted")
        if transaction.status == "posted":
            raise ValueError("Posted wallet transactions are immutable; create a reversal instead")

    allowed_topup_resolution_fields = {
        "status", "wallet_transaction_id", "resolved_by", "resolved_at", "updated_at",
    }
    for request_record in session.dirty:
        if not isinstance(request_record, TopUpRequest):
            continue
        state = inspect(request_record)
        if not state.persistent:
            continue
        previous_statuses = state.attrs.status.history.deleted
        previous_status = previous_statuses[0] if previous_statuses else request_record.status
        if previous_status != "pending":
            raise ValueError("Resolved top-up requests are immutable")
        changed_fields = {
            attr.key for attr in state.attrs
            if attr.history.has_changes()
        }
        if changed_fields - allowed_topup_resolution_fields:
            raise ValueError("Top-up request details are immutable after submission")
    for request_record in session.deleted:
        if isinstance(request_record, TopUpRequest):
            raise ValueError("Top-up requests are retained for audit and cannot be deleted")


@event.listens_for(Session, "before_flush")
def _prevent_pos_audit_mutation(session, _flush_context, _instances):
    immutable_records = (SalesTransaction, SalesItem, InventoryMovement, PurchaseAttempt)
    for record in session.dirty:
        if isinstance(record, immutable_records) and inspect(record).persistent:
            raise ValueError("POS sales, item snapshots, inventory movements, and purchase attempts are immutable")
    for record in session.deleted:
        if isinstance(record, immutable_records):
            raise ValueError("POS financial and audit records cannot be deleted")


@event.listens_for(Session, "before_flush")
def _validate_sale_refund_invariants(session, _flush_context, _instances):
    for refund in session.new:
        if not isinstance(refund, SaleRefund):
            continue
        with session.no_autoflush:
            sale = session.execute(select(SalesTransaction).where(
                SalesTransaction.school_id == refund.school_id,
                SalesTransaction.business_unit_id == refund.business_unit_id,
                SalesTransaction.id == refund.sales_transaction_id,
            )).scalar_one_or_none()
            wallet_tx = session.execute(select(WalletTransaction).where(
                WalletTransaction.school_id == refund.school_id,
                WalletTransaction.id == refund.wallet_transaction_id,
            )).scalar_one_or_none()
            journal = session.execute(select(JournalEntry).where(
                JournalEntry.school_id == refund.school_id,
                JournalEntry.id == refund.journal_entry_id,
            )).scalar_one_or_none()
        if (sale is None or sale.status != "posted" or refund.amount_minor != sale.amount_minor
                or wallet_tx is None or wallet_tx.kind != "refund" or wallet_tx.status != "posted"
                or wallet_tx.amount_minor != refund.amount_minor or wallet_tx.journal_entry_id != refund.journal_entry_id
                or journal is None or journal.status != "posted"):
            raise ValueError("Refund audit must match a full posted sale, wallet credit, and posted journal")


@event.listens_for(Session, "before_flush")
def _protect_rfid_card_audit(session, _flush_context, _instances):
    for record in session.dirty:
        if isinstance(record, RFIDCardEvent) and inspect(record).persistent:
            raise ValueError("RFID card audit events are immutable")
    for record in session.deleted:
        if isinstance(record, RFIDCardEvent):
            raise ValueError("RFID card audit events cannot be deleted")


@event.listens_for(Session, "before_flush")
def _protect_organization_application_audit(session, _flush_context, _instances):
    for record in session.dirty:
        if isinstance(record, OrganizationApplicationEvent) and inspect(record).persistent:
            raise ValueError("Organization onboarding audit events are immutable")
    for record in session.deleted:
        if isinstance(record, OrganizationApplicationEvent):
            raise ValueError("Organization onboarding audit events cannot be deleted")


@event.listens_for(Session, "before_flush")
def _protect_sale_refunds(session, _flush_context, _instances):
    for record in session.dirty:
        if isinstance(record, SaleRefund) and inspect(record).persistent:
            raise ValueError("Sale refund audit records are immutable")
    for record in session.deleted:
        if isinstance(record, SaleRefund):
            raise ValueError("Sale refund audit records cannot be deleted")


@event.listens_for(Session, "before_flush")
def _protect_wallet_limit_audit(session, _flush_context, _instances):
    for record in session.dirty:
        if isinstance(record, WalletLimitChange) and inspect(record).persistent:
            raise ValueError("Wallet limit audit records are immutable")
    for record in session.deleted:
        if isinstance(record, WalletLimitChange):
            raise ValueError("Wallet limit audit records cannot be deleted")


@event.listens_for(Session, "before_flush")
def _validate_settlement_transitions(session, _flush_context, _instances):
    immutable_fields = {"school_id", "business_unit_id", "reference", "idempotency_key", "amount_minor", "requested_by", "created_at"}
    for record in session.dirty:
        if not isinstance(record, SettlementRequest) or not inspect(record).persistent:
            continue
        state = inspect(record)
        changed = {attr.key for attr in state.attrs if attr.history.has_changes()}
        if changed & immutable_fields:
            raise ValueError("Settlement request details are immutable after submission")
        previous_statuses = state.attrs.status.history.deleted
        if not previous_statuses:
            raise ValueError("Settlement records may only change through an explicit status transition")
        previous_status = previous_statuses[0]
        allowed = {
            "submitted": {"approved", "rejected"},
            "approved": {"paid"},
        }
        if record.status not in allowed.get(previous_status, set()):
            raise ValueError("Invalid or duplicate settlement status transition")
        if record.status in {"approved", "rejected"} and (not record.reviewed_by or not record.reviewed_at):
            raise ValueError("Settlement review requires an authorized reviewer and timestamp")
        if record.status == "paid" and (
            not record.paid_by or not record.paid_at or not record.payment_reference or not record.journal_entry_id
        ):
            raise ValueError("Paid settlement requires payment reference, actor, timestamp, and journal entry")
    for record in session.deleted:
        if isinstance(record, SettlementRequest):
            raise ValueError("Settlement audit records cannot be deleted")
