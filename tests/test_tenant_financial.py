import unittest
from uuid import uuid4

from flask import Flask
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from database import (
    JournalEntry,
    JournalLine,
    LedgerAccount,
    MembershipPermission,
    Organization,
    Permission,
    OrganizationMembership,
    PlatformRoleAssignment,
    School,
    SchoolMembership,
    Student,
    TopUpRequest,
    User,
    Wallet,
    WalletTransaction,
    db,
)
from rbac import (
    TenantSelectionRequired,
    UnauthorizedTenant,
    accessible_school_ids,
    has_permission,
    has_platform_permission,
    initialize_rbac_catalog,
    resolve_active_school,
)
from wallet_service import (
    Conflict,
    Forbidden,
    InvalidAmount,
    NotFound,
    create_topup_request,
    initialize_school_ledger,
    resolve_topup_request,
)


class RelationalWalletTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(f"tenant-test-{uuid4()}")
        self.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI="sqlite://",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(self.app)
        with self.app.app_context():
            engine = db.engines[None]

            @event.listens_for(engine, "connect")
            def _enable_sqlite_foreign_keys(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

            db.create_all()
            initialize_rbac_catalog()
            org = Organization(name="Yayasan Uji", slug=f"yayasan-{uuid4().hex[:8]}")
            db.session.add(org)
            db.session.flush()
            self.org_id = org.id
            self.school_id = str(uuid4())
            self.other_school_id = str(uuid4())
            school = School(id=self.school_id, organization_id=org.id, name="Sekolah A", slug=f"sekolah-a-{uuid4().hex[:8]}")
            other_school = School(id=self.other_school_id, organization_id=org.id, name="Sekolah B", slug=f"sekolah-b-{uuid4().hex[:8]}")
            user = User(email=f"admin-{uuid4()}@example.test", full_name="Admin", password_hash="test-hash")
            student = Student(school_id=self.school_id, student_number="NIS-1", full_name="Siswa Satu")
            other_student = Student(school_id=self.other_school_id, student_number="NIS-1", full_name="Siswa Dua")
            db.session.add_all([school, other_school, user, student, other_student])
            db.session.flush()
            self.admin_id = user.id
            db.session.add(SchoolMembership(school_id=self.school_id, user_id=user.id, role_key="school_admin"))
            self.student_id = student.id
            self.other_student_id = other_student.id
            self.wallet_id = str(uuid4())
            db.session.add(Wallet(id=self.wallet_id, school_id=self.school_id, student_id=self.student_id, balance_minor=0))
            db.session.commit()
            initialize_school_ledger(self.school_id)

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def test_tenant_scoped_topup_posts_atomic_wallet_and_balanced_journal_once(self):
        with self.app.app_context():
            request_one = create_topup_request(
                school_id=self.school_id,
                student_id=self.student_id,
                amount_minor=25_000,
                requested_by=self.admin_id,
                idempotency_key="web-form-unique-001",
            )
            request_id = request_one.id
            repeated = create_topup_request(
                school_id=self.school_id,
                student_id=self.student_id,
                amount_minor=25_000,
                requested_by=self.admin_id,
                idempotency_key="web-form-unique-001",
            )
            self.assertEqual(request_id, repeated.id)
            wallet = db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one()
            self.assertEqual(wallet.balance_minor, 0, "a pending request must not credit a wallet")

            resolved = resolve_topup_request(
                school_id=self.school_id,
                request_id=request_id,
                resolved_by=self.admin_id,
                approve=True,
            )
            self.assertEqual(resolved.status, "approved")
            self.assertIsNotNone(resolved.wallet_transaction_id)
            db.session.remove()

            wallet = db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one()
            self.assertEqual(wallet.balance_minor, 25_000)
            transactions = db.session.execute(select(WalletTransaction)).scalars().all()
            self.assertEqual(len(transactions), 1)
            journal = db.session.execute(select(JournalEntry)).scalar_one()
            lines = db.session.execute(select(JournalLine).where(JournalLine.journal_entry_id == journal.id)).scalars().all()
            self.assertEqual(len(lines), 2)
            self.assertEqual(sum(line.debit_minor for line in lines), 25_000)
            self.assertEqual(sum(line.credit_minor for line in lines), 25_000)
            self.assertEqual(journal.status, "posted")
            journal_id = journal.id
            lines[0].memo = "tamper attempt"
            with self.assertRaises(ValueError):
                db.session.commit()
            db.session.rollback()
            db.session.remove()
            unchanged = db.session.execute(select(JournalLine).where(JournalLine.journal_entry_id == journal_id)).scalars().all()
            self.assertEqual({line.memo for line in unchanged}, {"Dana diterima", "Kewajiban saldo siswa"})
            db.session.remove()
            persisted_transaction = db.session.execute(select(WalletTransaction)).scalar_one()
            persisted_transaction.source = "tampered"
            with self.assertRaises(ValueError):
                db.session.commit()
            db.session.rollback()
            db.session.remove()
            persisted_request = db.session.execute(select(TopUpRequest).where(TopUpRequest.id == request_id)).scalar_one()
            persisted_request.amount_minor = 30_000
            with self.assertRaises(ValueError):
                db.session.commit()
            db.session.rollback()
            db.session.remove()

            with self.assertRaises(Conflict):
                resolve_topup_request(
                    school_id=self.school_id,
                    request_id=request_id,
                    resolved_by=self.admin_id,
                    approve=True,
                )
            db.session.remove()
            self.assertEqual(db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one().balance_minor, 25_000)
            self.assertEqual(db.session.execute(select(WalletTransaction)).scalars().all().__len__(), 1)

    def test_rejection_has_no_wallet_or_journal_effect(self):
        with self.app.app_context():
            request_record = create_topup_request(
                school_id=self.school_id,
                student_id=self.student_id,
                amount_minor=20_000,
                requested_by=self.admin_id,
                idempotency_key="web-form-reject-001",
            )
            resolve_topup_request(
                school_id=self.school_id,
                request_id=request_record.id,
                resolved_by=self.admin_id,
                approve=False,
            )
            db.session.remove()
            self.assertEqual(db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one().balance_minor, 0)
            self.assertEqual(db.session.execute(select(JournalEntry)).scalars().all(), [])
            self.assertEqual(db.session.execute(select(WalletTransaction)).scalars().all(), [])

    def test_unbalanced_posting_and_posted_mutation_are_rejected(self):
        with self.app.app_context():
            accounts = db.session.execute(select(LedgerAccount).where(LedgerAccount.school_id == self.school_id)).scalars().all()
            journal = JournalEntry(
                school_id=self.school_id,
                reference="JE-UNBALANCED-TEST",
                status="draft",
                description="Unbalanced test entry",
                created_by=self.admin_id,
            )
            db.session.add(journal)
            db.session.flush()
            db.session.add_all([
                JournalLine(school_id=self.school_id, journal_entry_id=journal.id, account_id=accounts[0].id, debit_minor=100, credit_minor=0),
                JournalLine(school_id=self.school_id, journal_entry_id=journal.id, account_id=accounts[1].id, debit_minor=0, credit_minor=90),
            ])
            journal.status = "posted"
            with self.assertRaises(ValueError):
                db.session.commit()
            db.session.rollback()
            self.assertEqual(db.session.execute(select(JournalEntry).where(JournalEntry.reference == "JE-UNBALANCED-TEST")).scalars().all(), [])

    def test_cross_school_student_and_wallet_references_are_rejected(self):
        with self.app.app_context():
            with self.assertRaises(Forbidden):
                create_topup_request(
                    school_id=self.other_school_id,
                    student_id=self.other_student_id,
                    amount_minor=20_000,
                    requested_by=self.admin_id,
                    idempotency_key="unauthorized-school",
                )
            with self.assertRaises(NotFound):
                create_topup_request(
                    school_id=self.school_id,
                    student_id=self.other_student_id,
                    amount_minor=20_000,
                    requested_by=self.admin_id,
                    idempotency_key="cross-tenant-request",
                )
            wrong_tenant_wallet = Wallet(
                school_id=self.school_id,
                student_id=self.other_student_id,
                balance_minor=5,
            )
            db.session.add(wrong_tenant_wallet)
            with self.assertRaises(IntegrityError):
                db.session.commit()
            db.session.rollback()

    def test_school_role_is_required_to_approve_topup(self):
        with self.app.app_context():
            teacher = User(email=f"teacher-{uuid4()}@example.test", full_name="Teacher", password_hash="test-hash")
            db.session.add(teacher)
            db.session.flush()
            db.session.add(SchoolMembership(school_id=self.school_id, user_id=teacher.id, role_key="teacher"))
            db.session.commit()
            teacher_id = teacher.id
            request_record = create_topup_request(
                school_id=self.school_id,
                student_id=self.student_id,
                amount_minor=20_000,
                requested_by=self.admin_id,
                idempotency_key="role-test-001",
            )
            with self.assertRaises(Forbidden):
                resolve_topup_request(
                    school_id=self.school_id,
                    request_id=request_record.id,
                    resolved_by=teacher_id,
                    approve=True,
                )
            saved = db.session.execute(select(TopUpRequest).where(TopUpRequest.id == request_record.id)).scalar_one()
            self.assertEqual(saved.status, "pending")

    def test_active_school_selection_and_role_permissions_are_tenant_scoped(self):
        with self.app.app_context():
            self.assertEqual(resolve_active_school(self.admin_id), self.school_id)
            self.assertTrue(has_permission(self.admin_id, self.school_id, "finance.journal.post"))
            self.assertFalse(has_permission(self.admin_id, self.other_school_id, "finance.journal.post"))
            teacher = User(email=f"teacher-{uuid4()}@example.test", full_name="Teacher", password_hash="test-hash")
            db.session.add(teacher)
            db.session.flush()
            db.session.add(SchoolMembership(school_id=self.school_id, user_id=teacher.id, role_key="teacher"))
            db.session.commit()
            self.assertTrue(has_permission(teacher.id, self.school_id, "attendance.record"))
            teacher_membership = db.session.execute(select(SchoolMembership).where(
                SchoolMembership.user_id == teacher.id,
                SchoolMembership.school_id == self.school_id,
            )).scalar_one()
            attendance_permission = db.session.execute(select(Permission).where(
                Permission.code == "attendance.record",
            )).scalar_one()
            db.session.add(MembershipPermission(
                membership_id=teacher_membership.id,
                permission_id=attendance_permission.id,
                school_id=self.school_id,
                granted=False,
            ))
            db.session.commit()
            self.assertFalse(has_permission(teacher.id, self.school_id, "attendance.record"), "explicit membership deny overrides the role grant")
            self.assertFalse(has_permission(teacher.id, self.school_id, "finance.journal.post"))
            self.assertFalse(has_permission(teacher.id, self.other_school_id, "attendance.record"))
            membership = SchoolMembership(school_id=self.other_school_id, user_id=self.admin_id, role_key="school_admin")
            db.session.add(membership)
            db.session.commit()
            with self.assertRaises(TenantSelectionRequired):
                resolve_active_school(self.admin_id)
            self.assertEqual(resolve_active_school(self.admin_id, self.other_school_id), self.other_school_id)
            with self.assertRaises(UnauthorizedTenant):
                resolve_active_school(teacher.id, self.other_school_id)
            supervisor = User(email=f"supervisor-{uuid4()}@example.test", full_name="Supervisor", password_hash="test-hash")
            db.session.add(supervisor)
            db.session.flush()
            db.session.add(OrganizationMembership(
                organization_id=self.org_id,
                user_id=supervisor.id,
                role_key="foundation_financial_supervisor",
            ))
            db.session.commit()
            self.assertIn(self.other_school_id, accessible_school_ids(supervisor.id))
            self.assertTrue(has_permission(supervisor.id, self.other_school_id, "finance.payment.approve"))
            self.assertFalse(has_permission(supervisor.id, self.other_school_id, "platform.tenants.manage"))
            self.assertFalse(has_permission(self.admin_id, self.school_id, "platform.tenants.manage"))
            self.assertFalse(has_platform_permission(self.admin_id, "platform.tenants.manage"))
            platform_assignment = PlatformRoleAssignment(user_id=self.admin_id, role_key="platform_super_admin")
            db.session.add(platform_assignment)
            db.session.commit()
            self.assertTrue(has_platform_permission(self.admin_id, "platform.tenants.manage"))
            platform_assignment.status = "suspended"
            db.session.commit()
            self.assertFalse(has_platform_permission(self.admin_id, "platform.tenants.manage"))
            organization = db.session.get(Organization, self.org_id)
            organization.status = "suspended"
            db.session.commit()
            self.assertEqual(accessible_school_ids(self.admin_id), set())
            self.assertFalse(has_permission(self.admin_id, self.school_id, "students.read"))

    def test_idempotency_payload_conflict_and_amount_bounds(self):
        with self.assertRaises(ValueError):
            TopUpRequest(amount_minor=20_000.5)
        with self.app.app_context():
            create_topup_request(
                school_id=self.school_id,
                student_id=self.student_id,
                amount_minor=20_000,
                requested_by=self.admin_id,
                idempotency_key="same-key",
            )
            with self.assertRaises(Conflict):
                create_topup_request(
                    school_id=self.school_id,
                    student_id=self.student_id,
                    amount_minor=30_000,
                    requested_by=self.admin_id,
                    idempotency_key="same-key",
                )
            for bad_amount, key in ((0, "zero"), (20_000.5, "float"), ("20.5", "decimal-string")):
                with self.subTest(amount=bad_amount), self.assertRaises(InvalidAmount):
                    create_topup_request(
                        school_id=self.school_id,
                        student_id=self.student_id,
                        amount_minor=bad_amount,
                        requested_by=self.admin_id,
                        idempotency_key=key,
                    )
            self.assertEqual(db.session.execute(select(TopUpRequest)).scalars().all().__len__(), 1)


if __name__ == "__main__":
    unittest.main()
