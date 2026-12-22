import base64
import io
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import app as app_module
import main as flask_entrypoint
from werkzeug.test import Client
from werkzeug.wrappers import Response


class PortalTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_data_file = app_module.DATA_FILE
        app_module.DATA_FILE = Path(self.temp_dir.name) / "db.json"
        fixture_path = Path(__file__).parent / "fixtures" / "demo_state.json"
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        fixture["schema_version"] = app_module.EMPTY_STATE_VERSION
        app_module.DATA_FILE.write_text(json.dumps(fixture), encoding="utf-8")
        app_module.app.config.update(TESTING=True, SECRET_KEY="test-only-secret", RELATIONAL_API_ENABLED=False)
        self.client = app_module.app.test_client()
        self.csrf = None

    def tearDown(self):
        app_module.DATA_FILE = self.old_data_file
        self.temp_dir.cleanup()

    @staticmethod
    def csrf_from(response):
        match = re.search(rb'name="_csrf_token" value="([^"]+)"', response.data)
        if not match:
            raise AssertionError("CSRF token was not rendered in the form")
        return match.group(1).decode()

    def post_form(self, path, data=None, **kwargs):
        payload = dict(data or {})
        payload["_csrf_token"] = self.csrf
        return self.client.post(path, data=payload, **kwargs)

    def login(self, role="nasabah", username="siswa01", password="siswa123"):
        endpoint = "/admin/login" if role == "admin" else "/"
        page = self.client.get(endpoint)
        response = self.client.post(endpoint, data={
            "username": username,
            "password": password,
            "_csrf_token": self.csrf_from(page),
        })
        if response.status_code == 302:
            dashboard = "/admin/dasboard" if role == "admin" else "/siswa/dasboard"
            rendered_dashboard = self.client.get(dashboard)
            self.csrf = self.csrf_from(rendered_dashboard)
        return response

    def test_schema_migration_preserves_existing_records_and_adds_bumm_collections(self):
        state = app_module.load_db()
        self.assertTrue(state["users"])
        self.assertTrue(state["students"])
        existing_users = list(state["users"])
        existing_students = list(state["students"])
        state["schema_version"] = 2
        state.pop("bumm_clients", None)
        state.pop("bumm_transactions", None)
        app_module.save_db(state)

        migrated = app_module.load_db()
        self.assertEqual(migrated["schema_version"], 4)
        persisted = json.loads(app_module.DATA_FILE.read_text(encoding="utf-8"))
        self.assertEqual(persisted["students"], existing_students)
        self.assertEqual(migrated["users"], existing_users)
        self.assertEqual(migrated["students"], existing_students)
        self.assertEqual(migrated["bumm_clients"], [])
        self.assertEqual(migrated["bumm_transactions"], [])

    def test_relational_api_is_disabled_by_default(self):
        self.assertEqual(self.client.get("/api/v1/session").status_code, 404)
        self.assertEqual(self.client.post("/api/v1/session", json={}).status_code, 404)

    def test_unimplemented_routes_do_not_render_fake_success_pages(self):
        self.assertEqual(self.client.get("/absensi").status_code, 404)
        self.assertEqual(self.client.get("/kegiatan-kbm").status_code, 404)

    def test_home_and_static_files_do_not_redirect(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn(b"PORTAL SISWA / NASABAH", home.data)
        self.assertIn(b'Login Admin Sekolah', home.data)
        self.assertIn(b'href="/admin/login"', home.data)
        self.assertIn(b'Login BUMM Client', home.data)
        self.assertIn(b'href="/bumm/login"', home.data)
        for path in ("/static/style.css", "/static/portal.css", "/static/ui-polish.css", "/static/app.js", "/static/student.css"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()

    def test_blank_release_starts_with_code_bootstrap_admin_and_no_business_data(self):
        app_module.DATA_FILE.write_text(json.dumps(app_module._empty_application_state()), encoding="utf-8")
        login_page = self.client.get("/admin/login")
        response = self.client.post("/admin/login", data={
            "username": "admin",
            "password": "FYY",
            "_csrf_token": self.csrf_from(login_page),
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/admin/dasboard")

        dashboard = self.client.get("/admin/dasboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"0", dashboard.data)
        students_page = self.client.get("/admin/siswa")
        self.assertEqual(students_page.status_code, 200)
        self.assertIn(b"0 akun siswa", students_page.data)
        state = app_module.load_db()
        self.assertEqual(state["users"], [])
        self.assertEqual(state["students"], [])

        students_page = self.client.get("/admin/siswa")
        csrf = re.search(rb'<meta name="csrf-token" content="([^"]+)"', students_page.data).group(1).decode()
        created = self.client.post("/api/admin/students", json={
            "name": "Siswa Baru",
            "class": "Kelas 1",
            "username": "siswa.baru",
            "password": "PasswordAwal123!",
        }, headers={"X-CSRF-Token": csrf})
        self.assertEqual(created.status_code, 201, created.data.decode())
        student_id = created.json["student"]["id"]
        transaction = self.client.post("/api/admin/transactions", json={
            "student_id": student_id,
            "type": "setor",
            "amount": 25000,
            "description": "Setoran awal",
        }, headers={"X-CSRF-Token": csrf})
        self.assertEqual(transaction.status_code, 201, transaction.data.decode())
        self.assertEqual(transaction.json["student"]["balance"], 25000)

    def test_admin_can_issue_spp_record_installment_and_print_receipt(self):
        self.login(role="admin", username="admin", password="admin123")
        page = self.client.get("/admin/keuangan")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Tagihan & SPP", page.data)
        student_id = app_module.load_db()["students"][0]["id"]
        period = "2099-11"
        initial = app_module.load_db()
        initial_bill_count = len(initial.get("bills", []))
        initial_payment_count = len(initial.get("payments", []))
        issued = self.post_form("/admin/keuangan/tagihan", {
            "student_id": student_id, "category": "bulanan", "title": "SPP Uji", "period": period,
            "due_date": "2099-11-30", "amount": "300000", "discount_amount": "20000", "discount_reason": "Beasiswa", "fine_amount": "0", "installment_allowed": "on", "idempotency_key": "b" * 32,
        })
        self.assertEqual(issued.status_code, 302)
        state = app_module.load_db()
        self.assertEqual(len(state["bills"]), initial_bill_count + 1)
        bill = next(row for row in state["bills"] if row.get("period") == period and row.get("student_id") == student_id)
        self.assertEqual(bill["paid_amount"], 0)
        self.assertEqual(bill["base_amount"], 300000)
        self.assertEqual(bill["discount_amount"], 20000)
        self.assertEqual(bill["amount"], 280000)
        paid = self.post_form(f"/admin/keuangan/tagihan/{bill['id']}/pembayaran", {
            "amount": "100000", "method": "transfer_bank", "external_reference": "BANK-TEST-001", "idempotency_key": "a" * 32,
        })
        self.assertEqual(paid.status_code, 302)
        state = app_module.load_db()
        bill = next(row for row in state["bills"] if row.get("id") == bill["id"])
        self.assertEqual(bill["paid_amount"], 100000)
        self.assertEqual(len(state["payments"]), initial_payment_count + 1)
        payment = next(row for row in state["payments"] if row.get("external_reference") == "BANK-TEST-001")
        receipt = self.client.get(f"/admin/keuangan/kuitansi/{payment['id']}")
        self.assertEqual(receipt.status_code, 200)
        self.assertIn(b"BANK-TEST-001", receipt.data)
        retry = self.post_form(f"/admin/keuangan/tagihan/{bill['id']}/pembayaran", {
            "amount": "100000", "method": "transfer_bank", "external_reference": "BANK-TEST-001", "idempotency_key": "a" * 32,
        })
        self.assertEqual(retry.status_code, 302)
        self.assertEqual(len(app_module.load_db()["payments"]), initial_payment_count + 1)
        duplicate_period = self.post_form("/admin/keuangan/tagihan", {
            "student_id": student_id, "category": "bulanan", "title": "SPP Uji Duplikat", "period": period,
            "due_date": "2099-11-30", "amount": "300000", "idempotency_key": "c" * 32,
        })
        self.assertEqual(duplicate_period.status_code, 302)
        self.assertEqual(len(app_module.load_db()["bills"]), initial_bill_count + 1)

    def test_admin_suite_pages_and_configuration_api(self):
        self.login(role="admin", username="admin", password="admin123")
        modules = ("overview", "configuration", "academic", "kbm", "attendance", "library", "wallet", "finance", "savings", "staff", "gallery", "reports")
        for module in modules:
            with self.subTest(module=module):
                response = self.client.get(f"/admin/fitur?module={module}")
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"Pengelolaan yayasan", response.data)
        unified_bumm = self.client.get("/admin/fitur?module=bumm")
        self.assertEqual(unified_bumm.status_code, 302)
        self.assertEqual(unified_bumm.location, "/bumm/operations")
        response = self.client.post("/api/admin/fitur/configuration/save", json={
            "institution_code": "SCHOOL-01", "institution_name": "Sekolah Uji",
            "leader_name": "Pimpinan", "address": "Jalan Uji", "academic_year": "2026/2027",
            "whatsapp_number": "", "logo_path": "",
        }, headers={"X-CSRF-Token": self.csrf})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(app_module.load_db()["school_config"]["institution_name"], "Sekolah Uji")
        upload = self.client.post("/admin/gallery/upload", data={
            "_csrf_token": self.csrf,
            "image": (io.BytesIO(b"not-an-image"), "fake.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(upload.status_code, 400)

    def test_bumm_operations_is_admin_management_and_keeps_client_login(self):
        self.login(role="admin", username="admin", password="admin123")
        response = self.client.get("/bumm/operations")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"BUMM Admin", response.data)
        self.assertIn(b"Buat akun BUMM Client", response.data)
        self.assertIn(b"Buka Login BUMM Client", response.data)
        self.assertNotIn(b"Masuk ke Unit Usaha", response.data)
        client_login = self.client.get("/bumm/login")
        self.assertEqual(client_login.status_code, 200)
        self.assertIn(b"Masuk sebagai BUMM Client", client_login.data)

    def test_admin_suite_modules_are_grouped_in_sidebar_not_page_tabs(self):
        self.login(role="admin", username="admin", password="admin123")
        response = self.client.get("/admin/fitur?module=kbm")
        self.assertEqual(response.status_code, 200)
        for href in (
            b'/admin/fitur?module=overview', b'/admin/fitur?module=configuration',
            b'/admin/fitur?module=academic', b'/admin/fitur?module=kbm',
            b'/admin/fitur?module=attendance', b'/admin/fitur?module=library',
            b'/admin/fitur?module=wallet', b'/admin/fitur?module=finance',
            b'/admin/fitur?module=savings', b'/admin/fitur?module=reports',
            b'/admin/fitur?module=staff',
            b'/admin/fitur?module=gallery',
        ):
            with self.subTest(href=href):
                self.assertIn(href, response.data)
        self.assertIn(b"ADMIN YAYASAN", response.data)
        self.assertIn(b"Pengelolaan yayasan", response.data)
        self.assertIn(b"Akademik & KBM", response.data)
        self.assertIn(b"Keuangan & teller", response.data)
        self.assertIn(b"BUMM \xc2\xb7 Unit Usaha", response.data)
        self.assertNotIn(b'data-nav-group="foundation-admin"', response.data)
        self.assertLess(response.data.index(b"BUMM \xc2\xb7 Unit Usaha"), response.data.index(b"Pengelolaan yayasan"))
        self.assertIn(b"data-nav-group=\"foundation-operations\"", response.data)
        self.assertNotIn(b"Bumm Admin", response.data)
        self.assertNotIn(b'aria-label="Modul administrasi"', response.data)

        legacy_bumm = self.client.get("/admin/fitur?module=bumm")
        self.assertEqual(legacy_bumm.status_code, 302)
        self.assertEqual(legacy_bumm.location, "/bumm/operations")

    def test_cloudinary_upload_returns_validated_secure_url_and_is_persisted(self):
        self.login(role="admin", username="admin", password="admin123")
        content = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        cloudinary_url = "https://res.cloudinary.com/school-cloud/image/upload/v1/fyyapik/gallery/test.png"
        with patch.dict(os.environ, {"CLOUDINARY_URL": "cloudinary://key:secret@school-cloud"}), patch.object(app_module, "upload_cloudinary_image", return_value=cloudinary_url) as upload_mock:
            uploaded = self.client.post("/admin/gallery/upload", data={"image": (io.BytesIO(content), "slide.png")}, headers={"X-CSRF-Token": self.csrf}, content_type="multipart/form-data")
            self.assertEqual(uploaded.status_code, 201, uploaded.get_json())
            self.assertEqual(uploaded.get_json()["image_path"], cloudinary_url)
            self.assertEqual(uploaded.get_json()["storage"], "cloudinary")
            upload_mock.assert_called_once()
            saved = self.client.post("/api/admin/fitur/gallery/create", json={"title": "Cloud Slide", "image_path": cloudinary_url, "album": "slider"}, headers={"X-CSRF-Token": self.csrf})
            self.assertEqual(saved.status_code, 200, saved.get_json())
            self.assertEqual(app_module.load_db()["gallery"][-1]["image_path"], cloudinary_url)
            rejected = self.client.post("/api/admin/fitur/gallery/create", json={"title": "Arbitrary", "image_path": "https://example.invalid/image.png", "album": "galeri"}, headers={"X-CSRF-Token": self.csrf})
            self.assertEqual(rejected.status_code, 400)

    def test_vercel_upload_fails_closed_without_cloudinary(self):
        self.login(role="admin", username="admin", password="admin123")
        image = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        old_vercel = app_module._is_vercel
        app_module._is_vercel = True
        try:
            with patch.dict(os.environ, {"CLOUDINARY_URL": ""}):
                response = self.client.post("/admin/gallery/upload", data={"image": (io.BytesIO(image), "slide.png")}, headers={"X-CSRF-Token": self.csrf}, content_type="multipart/form-data")
            self.assertEqual(response.status_code, 503)
            self.assertIn(b"CLOUDINARY_URL", response.data)
        finally:
            app_module._is_vercel = old_vercel

    def test_uploaded_gallery_image_is_public_only_when_published(self):
        self.login(role="admin", username="admin", password="admin123")
        old_instance_path = app_module.app.instance_path
        app_module.app.instance_path = str(Path(self.temp_dir.name) / "instance")
        try:
            content = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
            upload = self.client.post("/admin/gallery/upload", data={"image": (io.BytesIO(content), "slide.png")}, headers={"X-CSRF-Token": self.csrf}, content_type="multipart/form-data")
            self.assertEqual(upload.status_code, 201, upload.get_json())
            image_path = upload.get_json()["image_path"]
            self.assertEqual(self.client.get(image_path).status_code, 404)
            created = self.client.post("/api/admin/fitur/gallery/create", json={"title": "Slide Uji", "image_path": image_path, "album": "slider"}, headers={"X-CSRF-Token": self.csrf})
            self.assertEqual(created.status_code, 200, created.get_json())
            public_image = self.client.get(image_path)
            self.assertEqual(public_image.status_code, 200)
            self.assertEqual(public_image.data, content)
            public_image.close()
            archived = self.client.post("/api/admin/fitur/gallery/archive", json={"gallery_id": created.get_json()["record"]["id"]}, headers={"X-CSRF-Token": self.csrf})
            self.assertEqual(archived.status_code, 200)
            self.assertEqual(self.client.get(image_path).status_code, 404)
        finally:
            app_module.app.instance_path = old_instance_path

    def test_admin_uses_polished_light_theme_without_dark_mode_control(self):
        self.login(role="admin", username="admin", password="admin123")
        dashboard = self.client.get("/admin/dasboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"ui-polish.css", dashboard.data)
        self.assertNotIn(b"themeToggle", dashboard.data)
        self.assertNotIn(b"themeToggle", Path("public/static/app.js").read_bytes())
        self.assertNotIn(b"body.dark", Path("public/static/style.css").read_bytes())

    def test_siswa_is_nasabah_and_home_routes_share_the_same_portal(self):
        response = self.login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/siswa/dasboard")
        self.assertEqual(self.client.get("/", follow_redirects=False).location, "/siswa/dasboard")
        for path in ("/siswa", "/siswa/home", "/siswa/dasboard", "/nasabah", "/user"):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"RINGKASAN SISWA", response.data)
                self.assertIn(b"SISWA UJI SATU", response.data)
        dashboard = self.client.get("/siswa/dasboard")
        self.assertIn(b"Fitur Nasabah", dashboard.data)
        self.assertIn(b"Top up dompet", dashboard.data)
        self.assertIn(b"SPP & tagihan", dashboard.data)
        self.assertIn(b'href="/siswa/spp"', dashboard.data)
        topup_page = self.client.get("/siswa/wallet/top_up")
        self.assertEqual(topup_page.status_code, 200)
        self.assertIn(b'class="topup-request-form"', topup_page.data)
        self.assertIn(b"Status pengajuan", topup_page.data)
        spp_page = self.client.get("/siswa/spp", follow_redirects=False)
        self.assertEqual(spp_page.status_code, 200)
        self.assertIn(b"Tagihan SPP Bulanan", spp_page.data)
        self.assertIn(b"bill-card", spp_page.data)
        self.assertIn(b"SPP / Bulanan", spp_page.data)
        self.assertIn(b"SYAHRIYAH DESEMBER 2026", spp_page.data)
        self.assertNotIn(b"Layanan siswa", dashboard.data)
        self.assertIn(b"data-nav-group=\"student-finance\"", dashboard.data)
        self.assertNotIn(b"topbar-divider", dashboard.data)
        for path in ("/siswa/wallet", "/siswa/wallet/top_up", "/siswa/daftar-tagihan", "/siswa/riwayat-pembayaran", "/siswa/profile", "/siswa/angsuran", "/siswa/tabungan", "/siswa/infaq", "/siswa/pendidikan", "/siswa/notifications"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_native_flask_entrypoint_routes_home_and_static_files(self):
        self.assertIs(flask_entrypoint.app, app_module.app)
        client = Client(flask_entrypoint.app, Response)
        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn(b"PORTAL SISWA / NASABAH", home.data)
        for path in ("/static/style.css", "/static/portal.css", "/static/app.js"):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()

    def test_native_flask_entrypoint_routes_each_student_feature(self):
        client = Client(flask_entrypoint.app, Response)
        login_page = client.get("/")
        login = client.post(
            "/",
            data={
                "username": "siswa01",
                "password": "siswa123",
                "_csrf_token": self.csrf_from(login_page),
            },
        )
        self.assertEqual(login.status_code, 302)

        routes = {
            "/siswa/dasboard": b"RINGKASAN SISWA",
            "/siswa/wallet": b"<h1>Dompet</h1>",
            "/siswa/wallet/top_up": b"<h1>Ajukan isi saldo</h1>",
            "/siswa/spp": b"<h1>Tagihan SPP Bulanan</h1>",
            "/siswa/daftar-tagihan": b"<h1>Tagihan lainnya</h1>",
            "/siswa/riwayat-pembayaran": b"<h1>Riwayat pembayaran</h1>",
            "/siswa/angsuran": b"<h1>Angsuran tagihan</h1>",
            "/siswa/tabungan": b"<h1>Tabungan</h1>",
            "/siswa/infaq": b"<h1>Infaq</h1>",
            "/siswa/pendidikan": b"<h1>Pendidikan</h1>",
            "/siswa/profile": b"<h1>Profil Siswa / Nasabah</h1>",
            "/siswa/notifications": b"<h1>Informasi sekolah</h1>",
        }
        for path, marker in routes.items():
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(marker, response.data)
                if path != "/siswa/dasboard":
                    self.assertNotIn(b"Dashboard Siswa / Nasabah", response.data)

        tabbed = client.get("/siswa/wallet?tab=transaksi")
        self.assertEqual(tabbed.status_code, 200)
        self.assertIn(b"Riwayat transaksi", tabbed.data)

    def test_native_flask_entrypoint_preserves_secure_login_session(self):
        old_secure = app_module.app.config["SESSION_COOKIE_SECURE"]
        app_module.app.config.update(SESSION_COOKIE_SECURE=True)
        client = Client(flask_entrypoint.app, Response)
        base_url = "https://fyyapik.vercel.app"
        try:
            login_page = client.get("/", base_url=base_url)
            response = client.post(
                "/",
                data={
                    "username": "siswa01",
                    "password": "siswa123",
                    "_csrf_token": self.csrf_from(login_page),
                },
                base_url=base_url,
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.location, "/siswa/dasboard")
            cookie = response.headers.get("Set-Cookie", "")
            self.assertIn("HttpOnly", cookie)
            self.assertIn("Secure", cookie)
            self.assertIn("SameSite=Lax", cookie)
            dashboard = client.get("/siswa/home", base_url=base_url)
            self.assertEqual(dashboard.status_code, 200)
            self.assertIn(b"RINGKASAN SISWA", dashboard.data)
        finally:
            app_module.app.config.update(SESSION_COOKIE_SECURE=old_secure)

    def test_invalid_credentials_and_role_sessions(self):
        student_page = self.client.get("/")
        bad_student = self.client.post("/", data={"username": "siswa01", "password": "wrong", "_csrf_token": self.csrf_from(student_page)})
        self.assertEqual(bad_student.status_code, 200)
        self.assertIn(b"tidak sesuai", bad_student.data)
        admin_page = self.client.get("/admin/login")
        bad_admin = self.client.post("/admin/login", data={"username": "siswa01", "password": "siswa123", "_csrf_token": self.csrf_from(admin_page)})
        self.assertEqual(bad_admin.status_code, 200)
        self.assertIn(b"tidak sesuai", bad_admin.data)
        self.login()
        with self.client.session_transaction() as current_session:
            self.assertTrue(current_session.permanent)
        denied = self.client.get("/admin/dasboard")
        self.assertEqual(denied.status_code, 302)
        self.assertEqual(denied.location, "/siswa/dasboard")

    def test_topup_rejection_and_student_admin_isolation(self):
        self.login()
        request_response = self.post_form("/siswa/wallet/top_up", {"amount": "20000"})
        self.assertEqual(request_response.status_code, 302)
        request_id = app_module.load_db()["topup_requests"][0]["id"]
        denied_page = self.client.get("/admin/topup")
        self.assertEqual(denied_page.status_code, 302)
        self.assertEqual(denied_page.location, "/siswa/dasboard")
        denied_action = self.post_form(f"/admin/topup/{request_id}/approve")
        self.assertEqual(denied_action.status_code, 302)
        db = app_module.load_db()
        self.assertEqual(db["students"][0]["balance"], 244)
        self.assertEqual(db["topup_requests"][0]["status"], "Menunggu Verifikasi")
        self.post_form("/logout")
        self.login("admin", "admin", "admin123")
        rejected = self.post_form(f"/admin/topup/{request_id}/reject")
        self.assertEqual(rejected.status_code, 302)
        db = app_module.load_db()
        self.assertEqual(db["students"][0]["balance"], 244)
        self.assertEqual(db["topup_requests"][0]["status"], "Ditolak")
        self.assertEqual(len(db["transactions"]), 4)

    def test_csrf_required_and_logout_invalidates_session(self):
        self.login()
        missing_token = self.client.post("/logout")
        self.assertEqual(missing_token.status_code, 400)
        self.assertEqual(self.client.get("/siswa/dasboard").status_code, 200)
        old_cookie = self.client.get_cookie("session").value
        logout = self.post_form("/logout")
        self.assertEqual(logout.status_code, 302)
        self.assertIn("no-store", logout.headers.get("Cache-Control", ""))
        self.client.set_cookie("session", old_cookie)
        replayed_cookie = self.client.get("/siswa/dasboard")
        self.assertEqual(replayed_cookie.status_code, 302)
        self.assertTrue(replayed_cookie.location.startswith("/?next="))
        protected = self.client.get("/siswa/dasboard")
        self.assertEqual(protected.status_code, 302)
        self.assertTrue(protected.location.startswith("/?next="))

    def test_topup_validation_and_bill_checkout(self):
        self.login()
        bad_topup = self.post_form("/siswa/wallet/top_up", {"amount": "14999"}, follow_redirects=True)
        self.assertIn(b"Nominal top up harus antara Rp 15.000", bad_topup.data)
        good_topup = self.post_form("/siswa/wallet/top_up", {"amount": "50000"})
        self.assertEqual(good_topup.status_code, 302)
        db = app_module.load_db()
        self.assertEqual(db["students"][0]["balance"], 244, "requests must not credit funds before admin verifies receipt")
        request_id = db["topup_requests"][0]["id"]
        self.assertEqual(db["topup_requests"][0]["status"], "Menunggu Verifikasi")
        self.post_form("/logout")
        self.login("admin", "admin", "admin123")
        queue = self.client.get("/admin/topup")
        self.assertEqual(queue.status_code, 200)
        self.assertIn(request_id.encode(), queue.data)
        approval = self.post_form(f"/admin/topup/{request_id}/approve")
        self.assertEqual(approval.status_code, 302)
        duplicate_approval = self.post_form(f"/admin/topup/{request_id}/approve", follow_redirects=True)
        self.assertIn(b"sudah diproses", duplicate_approval.data)
        db = app_module.load_db()
        self.assertEqual(db["students"][0]["balance"], 50244)
        self.assertEqual(db["topup_requests"][0]["status"], "Disetujui")
        self.assertEqual(len(db["transactions"]), 5)
        self.post_form("/logout")
        self.login()
        bill = db["bills"][0]
        add = self.post_form(f"/siswa/cart/add/{bill['id']}")
        self.assertEqual(add.status_code, 302)
        checkout = self.post_form("/siswa/checkout")
        self.assertEqual(checkout.status_code, 302)
        db = app_module.load_db()
        self.assertEqual(db["students"][0]["balance"], 15244)
        self.assertEqual(db["bills"][0]["paid_amount"], db["bills"][0]["amount"])
        self.assertEqual(len(db["payments"]), 1)

    def test_student_profile_savings_infaq_and_installment_features(self):
        self.login()
        profile = self.post_form("/siswa/profile", {"email": "student@example.test", "phone": "081234567890"})
        self.assertEqual(profile.status_code, 302)
        self.post_form("/siswa/tabungan", {"action": "setor", "amount": "1500"})
        self.post_form("/siswa/tabungan", {"action": "tarik", "amount": "1000"})
        self.post_form("/siswa/wallet/top_up", {"amount": "15000"})
        request_id = app_module.load_db()["topup_requests"][0]["id"]
        self.post_form("/logout")
        self.login("admin", "admin", "admin123")
        self.post_form(f"/admin/topup/{request_id}/approve")
        self.post_form("/logout")
        self.login()
        self.post_form("/siswa/angsuran", {"bill_id": "BILL-001", "amount": "5000"})
        self.post_form("/siswa/infaq", {"amount": "1000", "note": "Infaq Jumat"})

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
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["student"]["balance"], 50244)
        logout = self.client.post("/logout", data={"_csrf_token": self.csrf})
        self.assertEqual(logout.status_code, 302)
        self.assertIn("no-store", logout.headers.get("Cache-Control", ""))
        self.assertEqual(self.client.get("/siswa/dasboard").status_code, 302)
        self.login()
        portal = self.client.get("/nasabah")
        self.assertEqual(portal.status_code, 200)
        self.assertIn(b"50.244", portal.data)
        wallet = self.client.get("/siswa/wallet?tab=transaksi")
        self.assertIn(b"Setoran tes", wallet.data)

    def test_admin_can_create_student_and_portal_account_atomically(self):
        self.login(role="admin", username="admin", password="admin123")
        page = self.client.get("/admin/siswa")
        self.assertIn(b"Daftar siswa", page.data)
        self.assertNotIn(b"studentCreateForm", page.data)
        create_page = self.client.get("/admin/siswa/tambah")
        self.assertEqual(create_page.status_code, 200)
        self.assertIn(b"studentCreateForm", create_page.data)
        wallet_page = self.client.get("/admin/transaksi-dompet")
        self.assertEqual(wallet_page.status_code, 200)
        self.assertIn(b"transactionForm", wallet_page.data)
        self.assertNotIn(b"studentCreateForm", wallet_page.data)
        response = self.client.post("/api/admin/students", json={
            "name": "Siswa Baru", "class": "X IPA 1", "student_id": "NEW-2026-01",
            "username": "siswa.baru", "password": "Passphrase!2026", "email": "baru@example.test",
        }, headers={"X-CSRF-Token": self.csrf})
        self.assertEqual(response.status_code, 201, response.get_json())
        created = response.get_json()["student"]
        self.assertEqual(created["id"], "NEW-2026-01")
        self.assertEqual(created["balance"], 0)
        state = app_module.load_db()
        user = next(row for row in state["users"] if row["username"] == "siswa.baru")
        self.assertEqual(user["student_id"], created["id"])
        self.assertNotEqual(user["password_hash"], "Passphrase!2026")
        duplicate = self.client.post("/api/admin/students", json={
            "name": "Duplikat", "class": "X IPA 1", "student_id": "NEW-2026-02",
            "username": "siswa.baru", "password": "AnotherPass!2026",
        }, headers={"X-CSRF-Token": self.csrf})
        self.assertEqual(duplicate.status_code, 409)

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
            headers={"X-CSRF-Token": self.csrf},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Saldo siswa tidak mencukupi", response.json["error"])


if __name__ == "__main__":
    unittest.main()
