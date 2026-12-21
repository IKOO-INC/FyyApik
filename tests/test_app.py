import tempfile
import unittest
from pathlib import Path

import app as app_module
from api.index import app as vercel_app
from werkzeug.test import Client
from werkzeug.wrappers import Response


class PortalTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        app_module.DATA_FILE = Path(self.temp_dir.name) / "db.json"
        app_module.app.config.update(TESTING=True, SECRET_KEY="test-only-secret")
        self.client = app_module.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def login(self, role, username, password):
        endpoint = "/admin" if role == "admin" else "/" if role in ("nasabah", "siswa", "guru") else "/login"
        return self.client.post(endpoint, data={"role": role, "username": username, "password": password})

    def test_home_and_static_files_do_not_redirect(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertEqual(home.location, None)
        for path in ("/static/style.css", "/static/portal.css", "/static/app.js"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()

    def test_root_logs_in_students_and_teachers_admin_logs_in_at_admin(self):
        response = self.client.get("/")
        self.assertIn(b"Login Nasabah", response.data)
        self.assertIn(b"wali01 / wali123", response.data)
        self.assertIn(b"guru01 / guru123", self.client.get("/?role=guru").data)
        self.login("siswa", "siswa01", "siswa123")
        self.assertEqual(self.client.get("/siswa").status_code, 200)
        self.client.post("/logout")
        self.login("guru", "guru01", "guru123")
        teacher_page = self.client.get("/guru")
        self.assertEqual(teacher_page.status_code, 200)
        self.assertIn(b"Daftar siswa kelas 7 7B", teacher_page.data)

    def test_vercel_rewrite_restores_home_and_static_path(self):
        client = Client(vercel_app, Response)
        home = client.get("/api/index?__vercel_path=%2F")
        self.assertEqual(home.status_code, 200)
        css = client.get("/api/index?__vercel_path=%2Fstatic%2Fportal.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("text/css", css.content_type)
        css.close()
        # Whether the host preserves the original path or not, the function fallback is the nasabah form.
        fallback = client.get("/api/index")
        self.assertEqual(fallback.status_code, 200)
        self.assertIn(b"Login Nasabah", fallback.data)
        self.assertIsNone(fallback.location)

    def test_admin_transaction_is_written_and_visible_to_user(self):
        self.login("admin", "admin", "admin123")
        response = self.client.post(
            "/api/admin/transactions",
            json={"student_id": "2351389023", "type": "setor", "amount": 50000, "description": "Setoran tes"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["student"]["balance"], 50244)
        self.client.post("/logout")
        self.login("nasabah", "wali01", "wali123")
        portal = self.client.get("/nasabah")
        self.assertEqual(portal.status_code, 200)
        self.assertIn(b"50.244", portal.data)
        self.assertIn(b"Setoran tes", portal.data)

    def test_admin_is_protected_and_insufficient_withdrawal_rejected(self):
        admin_login = self.client.get("/admin")
        self.assertEqual(admin_login.status_code, 200)
        self.assertIn(b"PORTAL ADMIN", admin_login.data)
        self.login("admin", "admin", "admin123")
        response = self.client.post(
            "/api/admin/transactions",
            json={"student_id": "2351389023", "type": "tarik", "amount": 10000},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Saldo siswa tidak mencukupi", response.json["error"])


if __name__ == "__main__":
    unittest.main()
