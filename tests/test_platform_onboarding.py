import re
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import app as app_module
from database import (
    Organization,
    OrganizationApplication,
    OrganizationApplicationEvent,
    OrganizationMembership,
    PlatformRoleAssignment,
    User,
    db,
)
from rbac import initialize_rbac_catalog
from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash


class PlatformOnboardingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_config = {
            key: app_module.app.config.get(key)
            for key in ("TESTING", "SECRET_KEY", "RELATIONAL_API_ENABLED", "SQLALCHEMY_DATABASE_URI")
        }
        app_module.app.config.update(
            TESTING=True,
            SECRET_KEY="platform-onboarding-test-secret",
            RELATIONAL_API_ENABLED=False,
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{Path(self.temp_dir.name) / 'platform.sqlite'}",
        )
        with app_module.app.app_context():
            db.engine.dispose()
            db.create_all()
            initialize_rbac_catalog()
            self.platform_user = User(
                email=f"platform-{uuid4().hex[:8]}@example.test",
                full_name="FyyApik Platform Admin",
                password_hash=generate_password_hash("platform-password-123"),
                status="active",
            )
            self.regular_user = User(
                email=f"school-{uuid4().hex[:8]}@example.test",
                full_name="School Admin",
                password_hash=generate_password_hash("school-password-123"),
                status="active",
            )
            db.session.add_all([self.platform_user, self.regular_user])
            db.session.flush()
            db.session.add(PlatformRoleAssignment(user_id=self.platform_user.id, role_key="platform_super_admin", status="active"))
            db.session.commit()
            self.platform_email = self.platform_user.email
            self.regular_email = self.regular_user.email
        self.platform = app_module.app.test_client()
        self.public = app_module.app.test_client()
        self.regular = app_module.app.test_client()

    def tearDown(self):
        with app_module.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        app_module.app.config.update(self.old_config)
        self.temp_dir.cleanup()

    @staticmethod
    def csrf(response):
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        if not match:
            raise AssertionError("CSRF token was not rendered")
        return match.group(1).decode()

    def login_platform(self):
        page = self.platform.get("/platform/login")
        response = self.platform.post("/platform/login", data={
            "_csrf_token": self.csrf(page),
            "email": self.platform_email,
            "password": "platform-password-123",
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn("/platform/applications", response.location)

    def submit_application(self):
        page = self.public.get("/yayasan/ajukan")
        response = self.public.post("/yayasan/ajukan", data={
            "_csrf_token": self.csrf(page),
            "organization_name": "Yayasan Bintang Pendidikan",
            "contact_name": "Ayu Kartika",
            "contact_email": "ayu-owner@example.test",
            "contact_phone": "+62 812 0000 0000",
            "message": "Dua sekolah dan satu koperasi.",
        })
        self.assertEqual(response.status_code, 302)
        with app_module.app.app_context():
            application = db.session.execute(select(OrganizationApplication).where(
                OrganizationApplication.contact_email == "ayu-owner@example.test",
            )).scalar_one()
            return application.id

    def post_application_update(self, application_id, status, training="not_started", data_received=False):
        page = self.platform.get("/platform/applications")
        return self.platform.post(f"/platform/applications/{application_id}/update", data={
            "_csrf_token": self.csrf(page),
            "status": status,
            "training_status": training,
            "data_received": "true" if data_received else "",
            "review_notes": f"Tindak lanjut {status}",
        })

    def test_public_application_is_reviewed_and_activated_atomically_after_requirements(self):
        application_id = self.submit_application()
        self.assertEqual(self.platform.get("/platform/applications").status_code, 302)
        self.login_platform()

        dashboard = self.platform.get("/platform/applications")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Yayasan Bintang Pendidikan", dashboard.data)
        self.assertIn(b"Kebutuhan awal", dashboard.data)

        # Workflow cannot skip contact, training completion, or data receipt.
        skipped = self.post_application_update(application_id, "data_received", "completed", True)
        self.assertEqual(skipped.status_code, 302)
        with app_module.app.app_context():
            app_record = db.session.get(OrganizationApplication, application_id)
            self.assertEqual(app_record.status, "submitted")

        self.post_application_update(application_id, "contacted", "scheduled")
        self.post_application_update(application_id, "training", "completed")
        not_ready = self.platform.post(f"/platform/applications/{application_id}/activate", data={
            "_csrf_token": self.csrf(self.platform.get("/platform/applications")),
            "owner_password": "owner-initial-password-123",
        })
        self.assertEqual(not_ready.status_code, 302)
        with app_module.app.app_context():
            self.assertEqual(db.session.get(OrganizationApplication, application_id).status, "training")

        self.post_application_update(application_id, "data_received", "completed", True)
        page = self.platform.get("/platform/applications")
        activated = self.platform.post(f"/platform/applications/{application_id}/activate", data={
            "_csrf_token": self.csrf(page),
            "owner_password": "owner-initial-password-123",
        })
        self.assertEqual(activated.status_code, 302)

        with app_module.app.app_context():
            application = db.session.get(OrganizationApplication, application_id)
            self.assertEqual(application.status, "approved")
            organization = db.session.get(Organization, application.organization_id)
            self.assertEqual(organization.name, "Yayasan Bintang Pendidikan")
            owner = db.session.execute(select(User).where(User.email == "ayu-owner@example.test")).scalar_one()
            self.assertTrue(check_password_hash(owner.password_hash, "owner-initial-password-123"))
            membership = db.session.execute(select(OrganizationMembership).where(
                OrganizationMembership.organization_id == organization.id,
                OrganizationMembership.user_id == owner.id,
            )).scalar_one()
            self.assertEqual(membership.role_key, "foundation_owner")
            events = db.session.execute(select(OrganizationApplicationEvent).where(
                OrganizationApplicationEvent.application_id == application_id,
            )).scalars().all()
            self.assertGreaterEqual(len(events), 5)
            data_event = next(event for event in events if event.to_status == "data_received")
            self.assertFalse(data_event.from_data_received)
            self.assertTrue(data_event.to_data_received)
            self.assertEqual(data_event.to_training_status, "completed")
            self.assertEqual(events[-1].action, "organization_activated")
            with self.assertRaisesRegex(ValueError, "immutable"):
                events[-1].note = "tampered"
                db.session.flush()
            db.session.rollback()
            self.assertEqual(db.session.get(OrganizationApplication, application_id).status, "approved")

        # Replaying activation cannot create a second organization or owner.
        page = self.platform.get("/platform/applications")
        replay = self.platform.post(f"/platform/applications/{application_id}/activate", data={
            "_csrf_token": self.csrf(page),
            "owner_password": "owner-initial-password-123",
        })
        self.assertEqual(replay.status_code, 302)
        with app_module.app.app_context():
            self.assertEqual(db.session.execute(select(Organization).where(
                Organization.name == "Yayasan Bintang Pendidikan",
            )).scalars().all().__len__(), 1)

    def test_platform_role_is_separate_from_school_admin_and_csrf_is_required(self):
        self.assertEqual(self.regular.get("/platform/applications").status_code, 302)
        login_page = self.regular.get("/platform/login")
        denied = self.regular.post("/platform/login", data={
            "_csrf_token": self.csrf(login_page),
            "email": self.regular_email,
            "password": "school-password-123",
        })
        self.assertEqual(denied.status_code, 200)
        self.assertIn(b"tidak sesuai", denied.data)

        self.login_platform()
        page = self.platform.get("/platform/applications")
        self.assertEqual(page.status_code, 200)
        bad_csrf = self.platform.post("/platform/applications/not-real/update", data={"status": "contacted"})
        self.assertEqual(bad_csrf.status_code, 400)
        # Platform sessions do not grant access to the school's legacy admin pages.
        self.assertEqual(self.platform.get("/admin/siswa").status_code, 302)

    def test_public_form_validates_and_never_claims_to_create_an_account(self):
        page = self.public.get("/yayasan/ajukan")
        invalid = self.public.post("/yayasan/ajukan", data={
            "_csrf_token": self.csrf(page),
            "organization_name": "Yayasan Uji",
            "contact_name": "Kontak",
            "contact_email": "not-an-email",
        })
        self.assertEqual(invalid.status_code, 400)
        self.assertIn(b"email narahubung tidak valid", invalid.data)
        with app_module.app.app_context():
            self.assertEqual(db.session.execute(select(OrganizationApplication)).scalars().all(), [])
            self.assertEqual(db.session.execute(select(Organization)).scalars().all(), [])


if __name__ == "__main__":
    unittest.main()
