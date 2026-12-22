import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import app as app_module
from database import (
    BusinessUnit,
    BusinessUnitMembership,
    Organization,
    School,
    SchoolMembership,
    Student,
    User,
    Wallet,
    db,
)
from wallet_service import initialize_school_ledger
from werkzeug.security import generate_password_hash


class CashlessPOSApiTests(unittest.TestCase):
    def setUp(self):
        self.previous_api = app_module.app.config.get("RELATIONAL_API_ENABLED", False)
        self.previous_simulator = app_module.app.config.get("POS_SIMULATOR_ENABLED", False)
        self.temp_dir = tempfile.TemporaryDirectory()
        app_module.app.config.update(
            TESTING=True,
            SECRET_KEY="pos-api-test-secret",
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{Path(self.temp_dir.name) / 'pos-api.sqlite'}",
            RELATIONAL_API_ENABLED=True,
            POS_SIMULATOR_ENABLED=True,
        )
        with app_module.app.app_context():
            db.engine.dispose()
            db.create_all()
            org = Organization(name="POS API Foundation", slug=f"pos-api-{uuid4().hex[:8]}")
            db.session.add(org)
            db.session.flush()
            school = School(organization_id=org.id, name="POS API School", slug=f"pos-api-school-{uuid4().hex[:8]}")
            cashier = User(email=f"cashier-{uuid4().hex}@test.invalid", full_name="Cashier", password_hash=generate_password_hash("cashier-secret"))
            manager = User(email=f"manager-{uuid4().hex}@test.invalid", full_name="Manager", password_hash=generate_password_hash("manager-secret"))
            db.session.add_all([school, cashier, manager])
            db.session.flush()
            student = Student(school_id=school.id, student_number="API-001", full_name="Siswa API")
            unit = BusinessUnit(organization_id=org.id, school_id=school.id, name="Kantin API", slug="kantin-api", pos_mode="canteen")
            db.session.add_all([student, unit])
            db.session.flush()
            db.session.add_all([
                SchoolMembership(school_id=school.id, user_id=cashier.id, role_key="cashier"),
                SchoolMembership(school_id=school.id, user_id=manager.id, role_key="school_admin"),
                BusinessUnitMembership(school_id=school.id, business_unit_id=unit.id, user_id=cashier.id, role="cashier"),
                BusinessUnitMembership(school_id=school.id, business_unit_id=unit.id, user_id=manager.id, role="manager"),
                Wallet(school_id=school.id, student_id=student.id, balance_minor=20_000, daily_limit_minor=8_000),
            ])
            db.session.commit()
            initialize_school_ledger(school.id)
            self.school_id = school.id
            self.unit_id = unit.id
            self.student_id = student.id
            self.cashier_email = cashier.email
            self.manager_email = manager.email
            self.cashier_client = app_module.app.test_client()
            self.manager_client = app_module.app.test_client()

    def tearDown(self):
        with app_module.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        app_module.app.config["RELATIONAL_API_ENABLED"] = self.previous_api
        app_module.app.config["POS_SIMULATOR_ENABLED"] = self.previous_simulator
        self.temp_dir.cleanup()

    def _csrf(self, client):
        return client.get("/api/v1/session").get_json()["csrf_token"]

    def _login(self, client, email, password):
        csrf = self._csrf(client)
        response = client.post("/api/v1/session", json={"email": email, "password": password, "school_id": self.school_id}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["csrf_token"]

    def test_simulated_canteen_sale_and_rejection_monitoring_are_role_scoped(self):
        cashier_csrf = self._login(self.cashier_client, self.cashier_email, "cashier-secret")
        units = self.cashier_client.get("/api/v1/pos/business-units")
        self.assertEqual(units.status_code, 200)
        self.assertTrue(units.get_json()["simulator"])
        self.assertEqual(units.get_json()["business_units"][0]["pos_mode"], "canteen")

        successful = self.cashier_client.post("/api/v1/pos/purchases", json={
            "business_unit_id": self.unit_id,
            "student_id": self.student_id,
            "amount_minor": 3_000,
        }, headers={"X-CSRF-Token": cashier_csrf, "Idempotency-Key": "api-purchase-001"})
        self.assertEqual(successful.status_code, 200, successful.get_json())
        self.assertEqual(successful.get_json()["payment_status"], "success")
        self.assertTrue(successful.get_json()["simulator"])

        rejected = self.cashier_client.post("/api/v1/pos/purchases", json={
            "business_unit_id": self.unit_id,
            "student_id": self.student_id,
            "amount_minor": 6_000,
        }, headers={"X-CSRF-Token": cashier_csrf, "Idempotency-Key": "api-purchase-002"})
        self.assertEqual(rejected.status_code, 200)
        self.assertEqual(rejected.get_json()["payment_status"], "rejected")
        self.assertEqual(rejected.get_json()["rejection_reason"], "daily_limit_exceeded")
        self.assertEqual(self.cashier_client.get("/api/v1/pos/rejections").get_json()["rejections"], [])

        manager_csrf = self._login(self.manager_client, self.manager_email, "manager-secret")
        manager_rejections = self.manager_client.get("/api/v1/pos/rejections")
        self.assertEqual(manager_rejections.status_code, 200)
        self.assertEqual(len(manager_rejections.get_json()["rejections"]), 1)
        self.assertEqual(manager_rejections.get_json()["rejections"][0]["reason"], "daily_limit_exceeded")
        self.assertTrue(manager_csrf)

    def test_simulator_is_explicitly_gated_when_disabled(self):
        app_module.app.config["POS_SIMULATOR_ENABLED"] = False
        response = self.cashier_client.get("/api/v1/pos/business-units")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.get_json()["simulator_enabled"])
        self.assertIn("no RFID hardware", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
