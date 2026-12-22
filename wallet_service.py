"""Transactional wallet and top-up services for the relational schema.

Callers must authorize the actor's active membership in ``school_id`` before
invoking these functions. Amounts are integer currency units (whole rupiah for
IDR); no floating-point arithmetic is used.
"""
from __future__ import annotations

from datetime import datetime, timezone
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import (
    JournalEntry,
    JournalLine,
    LedgerAccount,
    Organization,
    OrganizationMembership,
    School,
    SchoolMembership,
    Student,
    TopUpRequest,
    User,
    Wallet,
    WalletTransaction,
    db,
)


class WalletWorkflowError(Exception):
    """Expected business-rule failure; callers should return a safe 4xx response."""


class NotFound(WalletWorkflowError):
    pass


class Conflict(WalletWorkflowError):
    pass


class InvalidAmount(WalletWorkflowError):
    pass


class Forbidden(WalletWorkflowError):
    pass


class LedgerConfigurationError(WalletWorkflowError):
    pass


def _reference(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16].upper()}"


def initialize_school_ledger(school_id: str) -> None:
    """Create the baseline cash and student-wallet liability accounts.

    Run during school provisioning inside a transaction. Row-locking the school
    makes concurrent provisioning attempts serialize in PostgreSQL.
    """
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        school = session.execute(
            select(School).where(School.id == school_id).with_for_update()
        ).scalar_one_or_none()
        if school is None or school.status != "active":
            raise NotFound("Active school not found")
        if school.organization_id and session.execute(
            select(Organization).where(Organization.id == school.organization_id, Organization.status == "active")
        ).scalar_one_or_none() is None:
            raise NotFound("Active organization not found")
        existing = {
            item.code: item
            for item in session.execute(
                select(LedgerAccount).where(LedgerAccount.school_id == school_id)
            ).scalars()
        }
        baseline = (
            ("1000", "Kas sekolah", "asset"),
            ("2100", "Liabilitas saldo siswa", "liability"),
            ("2300", "Utang penjualan merchant", "liability"),
        )
        for code, name, account_type in baseline:
            if code not in existing:
                session.add(LedgerAccount(
                    school_id=school_id,
                    code=code,
                    name=name,
                    account_type=account_type,
                    currency=school.currency,
                    is_system=True,
                ))
        session.flush()


def _actor_has_school_scope(session, *, user_id: str, school: School, allowed_roles: set[str]) -> bool:
    user = session.execute(select(User).where(User.id == user_id, User.status == "active")).scalar_one_or_none()
    if user is None:
        return False
    if school.organization_id:
        organization = session.execute(select(Organization).where(
            Organization.id == school.organization_id,
            Organization.status == "active",
        )).scalar_one_or_none()
        if organization is None:
            return False
    direct = session.execute(
        select(SchoolMembership).where(
            SchoolMembership.school_id == school.id,
            SchoolMembership.user_id == user_id,
            SchoolMembership.status == "active",
        )
    ).scalar_one_or_none()
    if direct and direct.role_key in allowed_roles:
        return True
    if school.organization_id:
        organization_membership = session.execute(
            select(OrganizationMembership).where(
                OrganizationMembership.organization_id == school.organization_id,
                OrganizationMembership.user_id == user_id,
                OrganizationMembership.status == "active",
            )
        ).scalar_one_or_none()
        if organization_membership and organization_membership.role_key in allowed_roles:
            return True
    return False


REQUESTER_ROLES = {
    "student", "parent", "school_owner", "school_admin", "finance_admin",
    "finance_approver", "treasurer",
}
APPROVER_ROLES = {
    "school_owner", "school_admin", "finance_admin", "finance_approver",
    "treasurer", "foundation_owner", "foundation_admin",
    "foundation_financial_supervisor",
}


def create_topup_request(
    *, school_id: str, student_id: str, amount_minor: int,
    requested_by: str, idempotency_key: str,
) -> TopUpRequest:
    """Create a pending request without changing any wallet balance."""
    if isinstance(amount_minor, bool) or isinstance(amount_minor, float):
        raise InvalidAmount("Amount must be an integer; floating-point inputs are not accepted")
    raw_amount = str(amount_minor).strip()
    if not raw_amount.isdigit():
        raise InvalidAmount("Amount must be an integer")
    amount = int(raw_amount)
    if amount < 15_000 or amount > 5_000_000:
        raise InvalidAmount("IDR top-up requests must be between Rp 15.000 and Rp 5.000.000")
    key = (idempotency_key or "").strip()
    if not key or len(key) > 120:
        raise InvalidAmount("A valid idempotency key is required")

    try:
        with Session(db.engine, expire_on_commit=False) as session, session.begin():
            school = session.execute(select(School).where(School.id == school_id)).scalar_one_or_none()
            student = session.execute(
                select(Student).where(Student.school_id == school_id, Student.id == student_id)
            ).scalar_one_or_none()
            if school is None or school.status != "active":
                raise NotFound("Active school not found")
            if not _actor_has_school_scope(session, user_id=requested_by, school=school, allowed_roles=REQUESTER_ROLES):
                raise Forbidden("Actor cannot submit wallet top-ups for this school")
            if student is None or student.status != "active":
                raise NotFound("Active student not found in this school")
            existing = session.execute(
                select(TopUpRequest).where(
                    TopUpRequest.school_id == school_id,
                    TopUpRequest.idempotency_key == key,
                )
            ).scalar_one_or_none()
            if existing:
                if existing.student_id != student_id or existing.amount_minor != amount:
                    raise Conflict("Idempotency key was already used for a different request")
                return existing
            request_record = TopUpRequest(
                school_id=school_id,
                student_id=student_id,
                reference=_reference("TOPUP"),
                idempotency_key=key,
                amount_minor=amount,
                status="pending",
                requested_by=requested_by,
            )
            session.add(request_record)
            session.flush()
            return request_record
    except IntegrityError:
        # The unique (school_id, idempotency_key) constraint arbitrates races.
        # Re-read after rollback and return the winning request only if the
        # duplicate payload is identical; otherwise expose a business conflict.
        with Session(db.engine, expire_on_commit=False) as session:
            existing = session.execute(
                select(TopUpRequest).where(
                    TopUpRequest.school_id == school_id,
                    TopUpRequest.idempotency_key == key,
                )
            ).scalar_one_or_none()
            if existing is None:
                raise
            if existing.student_id != student_id or existing.amount_minor != amount:
                raise Conflict("Idempotency key was already used for a different request")
            return existing


def resolve_topup_request(
    *, school_id: str, request_id: str, resolved_by: str, approve: bool,
) -> TopUpRequest:
    """Approve/reject once; approval updates wallet and balanced GL atomically."""
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        # Scope the operation to an active tenant; lock the individual request
        # and wallet below so separate students can post concurrently.
        school = session.execute(
            select(School).where(School.id == school_id)
        ).scalar_one_or_none()
        if school is None or school.status != "active":
            raise NotFound("Active school not found")
        if not _actor_has_school_scope(session, user_id=resolved_by, school=school, allowed_roles=APPROVER_ROLES):
            raise Forbidden("Actor cannot resolve wallet top-ups for this school")
        request_record = session.execute(
            select(TopUpRequest).where(
                TopUpRequest.school_id == school_id,
                TopUpRequest.id == request_id,
            ).with_for_update()
        ).scalar_one_or_none()
        if request_record is None:
            raise NotFound("Top-up request not found in this school")
        if request_record.status != "pending":
            raise Conflict("Top-up request has already been resolved")
        now = datetime.now(timezone.utc)
        if not approve:
            request_record.status = "rejected"
            request_record.resolved_by = resolved_by
            request_record.resolved_at = now
            session.flush()
            return request_record

        student = session.execute(
            select(Student).where(
                Student.school_id == school_id,
                Student.id == request_record.student_id,
            ).with_for_update()
        ).scalar_one_or_none()
        wallet = session.execute(
            select(Wallet).where(
                Wallet.school_id == school_id,
                Wallet.student_id == request_record.student_id,
            ).with_for_update()
        ).scalar_one_or_none()
        if student is None or wallet is None or student.status != "active":
            raise NotFound("Student wallet not found in this school")
        if wallet.status != "active":
            raise Conflict("Student wallet is not active")

        accounts = {
            item.code: item
            for item in session.execute(
                select(LedgerAccount).where(LedgerAccount.school_id == school_id)
            ).scalars()
        }
        cash = accounts.get("1000")
        wallet_liability = accounts.get("2100")
        if cash is None or wallet_liability is None:
            raise LedgerConfigurationError("School chart of accounts has not been initialized")
        if cash.currency != wallet.currency or wallet_liability.currency != wallet.currency:
            raise LedgerConfigurationError("Wallet and ledger account currencies do not match")

        amount = request_record.amount_minor
        before = wallet.balance_minor
        after = before + amount
        reference = request_record.reference
        journal = JournalEntry(
            school_id=school_id,
            reference=f"JE-{reference}",
            status="draft",
            description="Verified student wallet top-up",
            created_by=resolved_by,
            posted_at=now,
        )
        session.add(journal)
        session.flush()
        transaction = WalletTransaction(
            id=str(uuid.uuid4()),
            school_id=school_id,
            wallet_id=wallet.id,
            journal_entry_id=journal.id,
            reference=reference,
            idempotency_key=f"topup:{request_record.id}",
            kind="topup",
            amount_minor=amount,
            balance_before_minor=before,
            balance_after_minor=after,
            status="posted",
            source="admin_verification",
            actor_user_id=resolved_by,
        )
        session.add(transaction)
        session.flush()
        session.add_all([
            JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=cash.id, debit_minor=amount, credit_minor=0, memo="Dana diterima"),
            JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=wallet_liability.id, debit_minor=0, credit_minor=amount, memo="Kewajiban saldo siswa"),
        ])
        wallet.balance_minor = after
        journal.status = "posted"
        request_record.status = "approved"
        request_record.wallet_transaction_id = transaction.id
        request_record.resolved_by = resolved_by
        request_record.resolved_at = now
        session.flush()
        return request_record
