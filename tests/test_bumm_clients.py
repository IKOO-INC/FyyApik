import json
import re
import tempfile
import unittest
from pathlib import Path

import app as app_module


class BUMMClientRoleTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_data_file = app_module.DATA_FILE
        app_module.DATA_FILE = Path(self.temp_dir.name) / "db.json"
        app_module.DATA_FILE.write_text(json.dumps(app_module._empty_application_state()), encoding="utf-8")
        self.old_config = {key: app_module.app.config.get(key) for key in ("TESTING", "SECRET_KEY", "RELATIONAL_API_ENABLED")}
        app_module.app.config.update(TESTING=True, SECRET_KEY="bumm-client-test-secret", RELATIONAL_API_ENABLED=False)
        self.admin = app_module.app.test_client()
        self.client = app_module.app.test_client()

    def tearDown(self):
        app_module.DATA_FILE = self.old_data_file
        app_module.app.config.update(self.old_config)
        self.temp_dir.cleanup()

    @staticmethod
    def csrf(page):
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', page.data)
        if not match:
            raise AssertionError("CSRF token was not rendered")
        return match.group(1).decode()

    def login_admin(self):
        page = self.admin.get("/admin/login")
        response = self.admin.post("/admin/login", data={
            "username": "admin", "password": "FYY", "_csrf_token": self.csrf(page),
        })
        self.assertEqual(response.status_code, 302)

    def test_client_role_is_separate_admin_creates_and_clears_audited_sales_balance(self):
        self.assertEqual(self.admin.get("/bumm/admin").status_code, 302)
        self.login_admin()
        admin_page = self.admin.get("/bumm/admin")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b"BUMM Admin", admin_page.data)
        self.assertIn(b"Buka Login BUMM Client", admin_page.data)

        create = self.admin.post("/bumm/admin/clients", data={
            "_csrf_token": self.csrf(admin_page),
            "display_name": "Koperasi Melati",
            "username": "melati",
            "password": "client-password-123",
        })
        self.assertEqual(create.status_code, 302)
        stored = app_module.load_db()["bumm_clients"][0]
        self.assertNotIn("client-password-123", stored["password_hash"])

        self.assertEqual(self.client.get("/bumm").status_code, 302)
        login_page = self.client.get("/bumm/login")
        login = self.client.post("/bumm/login", data={
            "_csrf_token": self.csrf(login_page),
            "username": "melati",
            "password": "client-password-123",
        })
        self.assertEqual(login.status_code, 302)
        self.assertEqual(login.location, "/bumm")
        self.assertEqual(self.client.get("/bumm/admin").status_code, 302)

        portal = self.client.get("/bumm")
        sale = self.client.post("/bumm/sales", data={
            "_csrf_token": self.csrf(portal),
            "description": "Penjualan hari ini",
            "amount_rupiah": "25000",
        })
        self.assertEqual(sale.status_code, 302)
        self.assertEqual(self.admin.get("/bumm/admin").status_code, 200)
        admin_page = self.admin.get("/bumm/admin")
        self.assertIn(b"Rp 25.000", admin_page.data)
        withdrawal = self.admin.post(f"/bumm/admin/clients/{stored['id']}/withdraw", data={
            "_csrf_token": self.csrf(admin_page),
        })
        self.assertEqual(withdrawal.status_code, 302)
        portal = self.client.get("/bumm")
        self.assertIn(b"Rp 0", portal.data)
        transactions = app_module.load_db()["bumm_transactions"]
        self.assertEqual([item["type"] for item in transactions], ["sale", "withdrawal"])
        self.assertEqual(sum(item["amount_rupiah"] for item in transactions), 0)

    def test_client_cannot_use_admin_or_other_clients_data(self):
        self.login_admin()
        admin_page = self.admin.get("/bumm/admin")
        self.admin.post("/bumm/admin/clients", data={
            "_csrf_token": self.csrf(admin_page), "display_name": "Satu", "username": "satu",
            "password": "password-client-123",
        })
        admin_page = self.admin.get("/bumm/admin")
        self.admin.post("/bumm/admin/clients", data={
            "_csrf_token": self.csrf(admin_page), "display_name": "Dua", "username": "dua",
            "password": "password-client-456",
        })
        login_page = self.client.get("/bumm/login")
        self.client.post("/bumm/login", data={
            "_csrf_token": self.csrf(login_page), "username": "satu", "password": "password-client-123",
        })
        page = self.client.get("/bumm")
        self.client.post("/bumm/sales", data={
            "_csrf_token": self.csrf(page), "description": "Sale pribadi", "amount_rupiah": "1000",
        })
        client_two = app_module.app.test_client()
        second_login_page = client_two.get("/bumm/login")
        client_two.post("/bumm/login", data={
            "_csrf_token": self.csrf(second_login_page), "username": "dua", "password": "password-client-456",
        })
        second_portal = client_two.get("/bumm")
        client_two.post("/bumm/sales", data={
            "_csrf_token": self.csrf(second_portal), "description": "Sale rahasia dua", "amount_rupiah": "2000",
        })
        own_portal = self.client.get("/bumm")
        self.assertIn(b"Sale pribadi", own_portal.data)
        self.assertNotIn(b"Sale rahasia dua", own_portal.data)
        self.assertEqual(self.client.get("/bumm/admin").status_code, 302)
        self.assertEqual(self.admin.get("/bumm").status_code, 302)


if __name__ == "__main__":
    unittest.main()
