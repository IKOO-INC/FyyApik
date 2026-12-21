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

    def login(self, role="nasabah", username="siswa01", password="siswa123"):
        endpoint = "/admin/login" if role == "admin" else "/"
        return self.client.post(endpoint, data={"username": username, "password": password})

    def test_home_and_static_files_do_not_redirect(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn(b"PORTAL SISWA / NASABAH", home.data)
        for path in ("/static/style.css", "/static/portal.css", "/static/app.js", "/static/student.css"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()

    def test_siswa_is_nasabah_and_home_routes_share_the_same_portal(self):
        response = self.login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/siswa/dasboard")
        self.assertEqual(self.client.get("/", follow_redirects=False).location, "/siswa/dasboard")
        for path in ("/siswa", "/siswa/home", "/siswa/dasboard", "/nasabah", "/user"):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"Layanan siswa", response.data)
                self.assertIn(b"M. FARHAN MUNIFUDIN", response.data)
        for path in ("/siswa/wallet", "/siswa/wallet/top_up", "/siswa/daftar-tagihan", "/siswa/profile", "/siswa/angsuran", "/siswa/tabungan", "/siswa/infaq", "/siswa/pendidikan", "/siswa/notifications"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_vercel_rewrite_restores_home_and_static_path(self):
        client = Client(vercel_app, Response)
        home = client.get("/api/index?__vercel_path=%2F")
        self.assertEqual(home.status_code, 200)
        css = client.get("/api/index?__vercel_path=%2Fstatic%2Fportal.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("text/css", css.content_type)
        css.close()
        fallback = client.get("/api/index")
        self.assertEqual(fallback.status_code, 200)
        self.assertIn(b"PORTAL SISWA / NASABAH", fallback.data)
        self.assertIsNone(fallback.location)

    def test_vercel_rewrite_preserves_secure_login_session(self):
        old_secure = app_module.app.config["SESSION_COOKIE_SECURE"]
        app_module.app.config.update(SESSION_COOKIE_SECURE=True)
        client = Client(vercel_app, Response)
        base_url = "https://fyyapik.vercel.app"
        try:
            response = client.post(
                "/api/index?__vercel_path=%2F",
                data={"username": "siswa01", "password": "siswa123"},
                base_url=base_url,
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.location, "/siswa/dasboard")
            dashboard = client.get(
                "/api/index?__vercel_path=%2Fsiswa%2Fhome",
                base_url=base_url,
            )
            self.assertEqual(dashboard.status_code, 200)
            self.assertIn(b"Layanan siswa", dashboard.data)
            # When a rewrite marker is absent, the function fallback must not
            # redirect the authenticated browser back into a rewrite loop.
            fallback = client.get("/api/index", base_url=base_url)
            self.assertEqual(fallback.status_code, 200)
            self.assertIn(b"Layanan siswa", fallback.data)

            admin_client = Client(vercel_app, Response)
            admin_login = admin_client.post(
                "/api/index?__vercel_path=%2Fadmin%2Flogin",
                data={"username": "admin", "password": "admin123"},
                base_url=base_url,
            )
            self.assertEqual(admin_login.status_code, 302)
            self.assertEqual(admin_login.location, "/admin/dasboard")
            admin_fallback = admin_client.get("/api/index", base_url=base_url)
            self.assertEqual(admin_fallback.status_code, 200)
            self.assertIn(b"RUANG KERJA ADMIN", admin_fallback.data)
        finally:
            app_module.app.config.update(SESSION_COOKIE_SECURE=old_secure)

    def test_topup_validation_and_bill_checkout(self):
        self.login()
        bad_topup = self.client.post("/siswa/wallet/top_up", data={"amount": "14999"}, follow_redirects=True)
        self.assertIn(b"harus antara Rp 15.000", bad_topup.data)
        good_topup = self.client.post("/siswa/wallet/top_up", data={"amount": "50000"})
        self.assertEqual(good_topup.status_code, 302)
        db = app_module.load_db()
        self.assertEqual(db["students"][0]["balance"], 50244)
        bill = db["bills"][0]
        add = self.client.post(f"/siswa/cart/add/{bill['id']}")
        self.assertEqual(add.status_code, 302)
        checkout = self.client.post("/siswa/checkout")
        self.assertEqual(checkout.status_code, 302)
        db = app_module.load_db()
        self.assertEqual(db["students"][0]["balance"], 15244)
        self.assertEqual(db["bills"][0]["paid_amount"], db["bills"][0]["amount"])
        self.assertEqual(len(db["payments"]), 1)

    def test_student_profile_savings_infaq_and_installment_features(self):
        self.login()
        profile = self.client.post("/siswa/profile", data={"email": "student@example.test", "phone": "081234567890"})
        self.assertEqual(profile.status_code, 302)
        self.client.post("/siswa/tabungan", data={"action": "setor", "amount": "1500"})
        self.client.post("/siswa/tabungan", data={"action": "tarik", "amount": "1000"})
        self.client.post("/siswa/wallet/top_up", data={"amount": "15000"})
        self.client.post("/siswa/angsuran", data={"bill_id": "BILL-001", "amount": "5000"})
        self.client.post("/siswa/infaq", data={"amount": "1000", "note": "Infaq Jumat"})

        db = app_module.load_db()
        student = db["students"][0]
        self.assertEqual(student["email"], "student@example.test")
        self.assertEqual(student["phone"], "081234567890")
        self.assertEqual(student["savings_balance"], 250500)
        self.assertEqual(student["balance"], 9244)
        self.assertEqual(db["bills"][0]["paid_amount"], 5000)
        self.assertEqual(len(db["infaq_transactions"]), 1)
        history = self.client.get("/siswa/riwayat-pembayaran")
        self.assertIn(b"Angsuran", history.data)

    def test_admin_transaction_is_written_and_visible_to_nasabah(self):
        self.login("admin", "admin", "admin123")
        response = self.client.post(
            "/api/admin/transactions",
            json={"student_id": "2351389023", "type": "setor", "amount": 50000, "description": "Setoran tes"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["student"]["balance"], 50244)
        self.client.post("/logout")
        self.login()
        portal = self.client.get("/nasabah")
        self.assertEqual(portal.status_code, 200)
        self.assertIn(b"50.244", portal.data)
        wallet = self.client.get("/siswa/wallet?tab=transaksi")
        self.assertIn(b"Setoran tes", wallet.data)

    def test_admin_is_separate_and_insufficient_withdrawal_rejected(self):
        student_login = self.client.get("/")
        self.assertEqual(student_login.status_code, 200)
        self.assertIn(b"Login Siswa / Nasabah", student_login.data)
        admin_login = self.client.get("/admin/login")
        self.assertEqual(admin_login.status_code, 200)
        self.assertIn(b"PORTAL ADMIN SEKOLAH", admin_login.data)
        self.assertIn(b"admin-login-wrap", admin_login.data)
        admin_post = self.login("admin", "admin", "admin123")
        self.assertEqual(admin_post.status_code, 302)
        self.assertEqual(admin_post.location, "/admin/dasboard")
        self.assertEqual(self.client.get("/admin/dasboard").status_code, 200)
        response = self.client.post(
            "/api/admin/transactions",
            json={"student_id": "2351389023", "type": "tarik", "amount": 10000},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Saldo siswa tidak mencukupi", response.json["error"])


if __name__ == "__main__":
    unittest.main()
