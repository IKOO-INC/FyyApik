import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import app as app_module
from database import (
    Organization,
    School,
    SchoolMembership,
    Student,
    StudentAccount,
    User,
    Wallet,
    db,
)
from rbac import initialize_rbac_catalog
from wallet_service import initialize_school_ledger
from werkzeug.security import generate_password_hash


class RelationalWalletApiTests(unittest.TestCase):
    def setUp(self):
        self.previous_api_enabled = app_module.app.config.get("RELATIONAL_API_ENABLED", False)
        self.temp_dir = tempfile.TemporaryDirectory()
        app_module.app.config.update(
            TESTING=True,
            SECRET_KEY="relational-api-test-secret",
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{Path(self.temp_dir.name) / 'relational.sqlite'}",
            RELATIONAL_API_ENABLED=True,
        )
        with app_module.app.app_context():
            db.engine.dispose()
            db.create_all()
            initialize_rbac_catalog()
            org = Organization(name="Tenant API Test", slug=f"api-org-{uuid4().hex[:8]}")
            db.session.add(org)
            db.session.flush()
            school = School(organization_id=org.id, name="School API Test", slug=f"api-school-{uuid4().hex[:8]}")
            other_school = School(organization_id=org.id, name="Other School", slug=f"api-other-{uuid4().hex[:8]}")
            admin = User(email=f"admin-{uuid4().hex}@example.test", full_name="Finance Admin", password_hash=generate_password_hash("admin-secret"))
            student_user = User(email=f"student-{uuid4().hex}@example.test", full_name="Student User", password_hash=generate_password_hash("student-secret"))
            db.session.add_all([school, other_school, admin, student_user])
            db.session.flush()
            student = Student(school_id=school.id, student_number="STU-100", full_name="Student One")
            foreign_student = Student(school_id=other_school.id, student_number="STU-200", full_name="Other Tenant Student")
            db.session.add_all([student, foreign_student])
            db.session.flush()
            db.session.add_all([
                SchoolMembership(school_id=school.id, user_id=admin.id, role_key="school_admin"),
                SchoolMembership(school_id=school.id, user_id=student_user.id, role_key="student"),
                SchoolMembership(school_id=other_school.id, user_id=admin.id, role_key="school_admin"),
                StudentAccount(school_id=school.id, student_id=student.id, user_id=student_user.id),
                StudentAccount(school_id=other_school.id, student_id=foreign_student.id, user_id=student_user.id),
                Wallet(school_id=school.id, student_id=student.id, balance_minor=0, daily_limit_minor=25000, weekly_limit_minor=100000),
                Wallet(school_id=other_school.id, student_id=foreign_student.id, balance_minor=90000),
            ])
            db.session.commit()
            self.org_id = org.id
            self.school_id = school.id
            self.other_school_id = other_school.id
            self.admin_email = admin.email
            self.student_email = student_user.email
            self.student_id = student.id
            self.foreign_student_id = foreign_student.id
            self.admin_client = app_module.app.test_client()
            self.student_client = app_module.app.test_client()
            initialize_school_ledger(school.id)

    def tearDown(self):
        with app_module.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        app_module.app.config["RELATIONAL_API_ENABLED"] = self.previous_api_enabled
        self.temp_dir.cleanup()

    @staticmethod
    def _csrf(client):
        response = client.get("/api/v1/session")
        return response.get_json()["csrf_token"]

    def _login(self, client, email, password, school_id=None):
        csrf = self._csrf(client)
        payload = {"email": email, "password": password}
        if school_id:
            payload["school_id"] = school_id
        response = client.post("/api/v1/session", json=payload, headers={"X-CSRF-Token": csrf})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["csrf_token"]

    def test_student_to_admin_topup_flow_posts_once_and_is_tenant_scoped(self):
        selection_csrf = self._csrf(self.student_client)
        forged_school = self.student_client.post("/api/v1/session", json={
            "email": self.student_email,
            "password": "student-secret",
            "school_id": self.other_school_id,
        }, headers={"X-CSRF-Token": selection_csrf})
        self.assertEqual(forged_school.status_code, 403)
        student_csrf = self._login(self.student_client, self.student_email, "student-secret", self.school_id)

        missing_csrf = self.student_client.post("/api/v1/wallet/topups", json={
            "student_id": self.student_id,
            "amount_minor": 25000,
        })
        self.assertEqual(missing_csrf.status_code, 400)

        created = self.student_client.post("/api/v1/wallet/topups", json={
            "student_id": self.student_id,
            "amount_minor": 25000,
        }, headers={"X-CSRF-Token": student_csrf, "Idempotency-Key": "api-topup-001"})
        self.assertEqual(created.status_code, 201, created.get_json())
        request_id = created.get_json()["id"]
        duplicate_submission = self.student_client.post("/api/v1/wallet/topups", json={
            "student_id": self.student_id,
            "amount_minor": 25000,
        }, headers={"X-CSRF-Token": student_csrf, "Idempotency-Key": "api-topup-001"})
        self.assertEqual(duplicate_submission.status_code, 201)
        self.assertEqual(duplicate_submission.get_json()["id"], request_id)
        wallet_before = self.student_client.get("/api/v1/wallet")
        self.assertEqual(wallet_before.status_code, 200, wallet_before.get_json())
        self.assertEqual(wallet_before.get_json()["wallet"]["balance_minor"], 0)

        foreign_request = self.student_client.post("/api/v1/wallet/topups", json={
            "student_id": self.foreign_student_id,
            "amount_minor": 25000,
        }, headers={"X-CSRF-Token": student_csrf, "Idempotency-Key": "api-topup-foreign"})
        self.assertEqual(foreign_request.status_code, 404)

        admin_selection_csrf = self._csrf(self.admin_client)
        selection_required = self.admin_client.post("/api/v1/session", json={
            "email": self.admin_email,
            "password": "admin-secret",
        }, headers={"X-CSRF-Token": admin_selection_csrf})
        self.assertEqual(selection_required.status_code, 409)
        self.assertEqual(len(selection_required.get_json()["schools"]), 2)
        admin_csrf = self._login(self.admin_client, self.admin_email, "admin-secret", self.school_id)
        queue = self.admin_client.get("/api/v1/admin/topups")
        self.assertEqual(queue.status_code, 200, queue.get_json())
        self.assertEqual([item["id"] for item in queue.get_json()["topups"]], [request_id])
        rejected_cross_tenant = self.admin_client.post(
            f"/api/v1/admin/topups/not-a-school-request/approve",
            json={}, headers={"X-CSRF-Token": admin_csrf},
        )
        self.assertEqual(rejected_cross_tenant.status_code, 404)

        approved = self.admin_client.post(
            f"/api/v1/admin/topups/{request_id}/approve",
            json={}, headers={"X-CSRF-Token": admin_csrf},
        )
        self.assertEqual(approved.status_code, 200, approved.get_json())
        self.assertEqual(approved.get_json()["status"], "approved")
        duplicate = self.admin_client.post(
            f"/api/v1/admin/topups/{request_id}/approve",
            json={}, headers={"X-CSRF-Token": admin_csrf},
        )
        self.assertEqual(duplicate.status_code, 409)

        final_wallet = self.student_client.get("/api/v1/wallet")
        self.assertEqual(final_wallet.get_json()["wallet"]["balance_minor"], 25000)
        self.assertEqual(len(final_wallet.get_json()["transactions"]), 1)

        second_student_session = app_module.app.test_client()
        self._login(second_student_session, self.student_email, "student-secret", self.school_id)
        logged_out = self.student_client.delete("/api/v1/session", headers={"X-CSRF-Token": student_csrf})
        self.assertEqual(logged_out.status_code, 200)
        self.assertEqual(second_student_session.get("/api/v1/wallet").status_code, 401, "relational logout revokes other sessions")

        with app_module.app.app_context():
            db.session.remove()
            from sqlalchemy import select
            other_wallet = db.session.execute(select(Wallet).where(
                Wallet.school_id == self.other_school_id,
                Wallet.student_id == self.foreign_student_id,
            )).scalar_one()
            self.assertEqual(other_wallet.balance_minor, 90000)
