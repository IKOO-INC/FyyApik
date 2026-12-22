import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

import app as app_module
from database import (
    BusinessUnit,
    BusinessUnitMembership,
    Organization,
    OrganizationMembership,
    School,
    SchoolMembership,
    Student,
    User,
    Wallet,
    db,
)
from rbac import initialize_rbac_catalog
from wallet_service import initialize_school_ledger
from werkzeug.security import generate_password_hash


class BUMMApiTests(unittest.TestCase):
    def setUp(self):
        self.previous_config = {key: app_module.app.config.get(key) for key in ("RELATIONAL_API_ENABLED", "POS_SIMULATOR_ENABLED", "SECRET_KEY", "RFID_UID_HMAC_KEY")}
        self.temp_dir = tempfile.TemporaryDirectory()
        app_module.app.config.update(
            TESTING=True,
            SECRET_KEY="bumm-api-test-secret",
            SQLALCHEMY_DATABASE_URI=f"sqlite:///{Path(self.temp_dir.name) / 'bumm.sqlite'}",
            RELATIONAL_API_ENABLED=True,
            POS_SIMULATOR_ENABLED=True,
        )
        with app_module.app.app_context():
            db.engine.dispose()
            db.create_all()
            initialize_rbac_catalog()
            self.org = Organization(name="BUMM Foundation", slug=f"bumm-org-{uuid4().hex[:8]}")
            db.session.add(self.org)
            db.session.flush()
            self.school = School(organization_id=self.org.id, name="BUMM School", slug=f"bumm-school-{uuid4().hex[:8]}")
            self.admin = User(email=f"admin-{uuid4().hex}@example.test", full_name="BUMM Admin", password_hash=generate_password_hash("admin-secret"))
            self.founder = User(email=f"founder-{uuid4().hex}@example.test", full_name="Foundation Owner", password_hash=generate_password_hash("founder-secret"))
            self.cashier = User(email=f"cashier-{uuid4().hex}@example.test", full_name="POS Cashier", password_hash=generate_password_hash("cashier-secret"))
            self.student = Student(school_id="pending", student_number="BUMM-1", full_name="Siswa BUMM")
            db.session.add_all([self.school, self.admin, self.founder, self.cashier])
            db.session.flush()
            self.student.school_id = self.school.id
            db.session.add(self.student)
            db.session.flush()
            self.unit = BusinessUnit(organization_id=self.org.id, school_id=self.school.id, name="Kantin", slug="kantin", pos_mode="retail", category="retail")
            db.session.add(self.unit)
            db.session.flush()
            db.session.add_all([
                SchoolMembership(school_id=self.school.id, user_id=self.admin.id, role_key="school_admin"),
                SchoolMembership(school_id=self.school.id, user_id=self.cashier.id, role_key="cashier"),
                OrganizationMembership(organization_id=self.org.id, user_id=self.founder.id, role_key="foundation_owner"),
                BusinessUnitMembership(school_id=self.school.id, business_unit_id=self.unit.id, user_id=self.admin.id, role="admin"),
                BusinessUnitMembership(school_id=self.school.id, business_unit_id=self.unit.id, user_id=self.cashier.id, role="cashier"),
                Wallet(school_id=self.school.id, student_id=self.student.id, balance_minor=50000, daily_limit_minor=40000, per_transaction_limit_minor=30000),
            ])
            db.session.commit()
            initialize_school_ledger(self.school.id)
            self.school_id, self.org_id, self.unit_id = self.school.id, self.org.id, self.unit.id
            self.admin_email, self.founder_email, self.cashier_email = self.admin.email, self.founder.email, self.cashier.email
            self.student_id = self.student.id
            self.admin_client = app_module.app.test_client()
            self.founder_client = app_module.app.test_client()
            self.cashier_client = app_module.app.test_client()

    def tearDown(self):
        with app_module.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        for key, value in self.previous_config.items():
            app_module.app.config[key] = value
        self.temp_dir.cleanup()

    def login(self, client, email, password):
        csrf = client.get("/api/v1/session").get_json()["csrf_token"]
        response = client.post("/api/v1/session", json={"email": email, "password": password, "school_id": self.school_id}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["csrf_token"]

    def post(self, client, csrf, path, payload, key=None):
        headers = {"X-CSRF-Token": csrf}
        if key:
            headers["Idempotency-Key"] = key
        return client.post(path, json=payload, headers=headers)

    def test_bumm_client_and_tenant_scoped_unit_product_member_workflows(self):
        denied = self.admin_client.get("/bumm/operations")
        self.assertEqual(denied.status_code, 302)
        self.assertIn("/admin/login", denied.location)
        login_page = self.admin_client.get("/admin/login")
        csrf = login_page.get_data(as_text=True).split('name="_csrf_token" value="', 1)[1].split('"', 1)[0]
        self.admin_client.post("/admin/login", data={"username": "admin", "password": "FYY", "_csrf_token": csrf})
        operations = self.admin_client.get("/bumm/operations")
        self.assertEqual(operations.status_code, 200)
        self.assertIn(b"BUMM \xc2\xb7 Unit Usaha", operations.data)
        self.assertIn(b"BUMM Admin", operations.data)
        self.assertIn(b"Buat akun BUMM Client", operations.data)
        self.assertIn(b"Buka Login BUMM Client", operations.data)
        self.assertNotIn(b"Masuk ke Unit Usaha", operations.data)
        page = self.admin_client.get("/bumm/login")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"BUMM Client", page.data)
        self.assertEqual(self.admin_client.get("/bumm").status_code, 302)
        csrf = self.login(self.admin_client, self.admin_email, "admin-secret")
        overview = self.admin_client.get("/api/v1/bumm/overview")
        self.assertEqual(overview.status_code, 200, overview.get_json())
        self.assertEqual(overview.get_json()["units"][0]["id"], self.unit_id)

        created = self.post(self.admin_client, csrf, "/api/v1/bumm/units", {
            "name": "Koperasi Siswa", "category": "koperasi", "pos_mode": "retail", "manager_email": self.cashier_email,
        })
        self.assertEqual(created.status_code, 201, created.get_json())
        new_unit_id = created.get_json()["id"]
        product = self.post(self.admin_client, csrf, f"/api/v1/bumm/units/{new_unit_id}/products", {
            "sku": "BOOK-1", "barcode": "899001", "name": "Buku Tulis", "unit_price_minor": 7500, "stock_quantity": 3,
        })
        self.assertEqual(product.status_code, 201, product.get_json())
        products = self.admin_client.get(f"/api/v1/bumm/units/{new_unit_id}/products").get_json()["products"]
        self.assertEqual(products[0]["stock_quantity"], 3)
        restock = self.post(self.admin_client, csrf, f"/api/v1/bumm/units/{new_unit_id}/products/{product.get_json()['id']}/restock", {"quantity": 2})
        self.assertEqual(restock.status_code, 200, restock.get_json())
        self.assertEqual(restock.get_json()["stock_quantity"], 5)

        member = self.post(self.admin_client, csrf, f"/api/v1/bumm/units/{self.unit_id}/members", {"email": self.founder_email, "role": "inventory_staff"})
        self.assertEqual(member.status_code, 201, member.get_json())
        forbidden = self.post(self.admin_client, csrf, f"/api/v1/bumm/units/{self.unit_id}/members", {"email": "outsider@example.test", "role": "manager"})
        self.assertEqual(forbidden.status_code, 404)
        foreign = self.admin_client.get(f"/api/v1/bumm/units/{uuid4()}/products")
        self.assertEqual(foreign.status_code, 404)

    def test_settlement_request_review_payment_is_idempotent_and_balanced(self):
        cashier_csrf = self.login(self.cashier_client, self.cashier_email, "cashier-secret")
        product = self.post(self.admin_client, self.login(self.admin_client, self.admin_email, "admin-secret"), f"/api/v1/bumm/units/{self.unit_id}/products", {
            "sku": "SNACK-1", "name": "Roti", "unit_price_minor": 5000, "stock_quantity": 10,
        })
        self.assertEqual(product.status_code, 201, product.get_json())
        sale = self.post(self.cashier_client, cashier_csrf, "/api/v1/pos/purchases", {
            "business_unit_id": self.unit_id, "student_id": self.student_id,
            "items": [{"product_id": product.get_json()["id"], "quantity": 2}],
        }, key="bumm-sale-1")
        self.assertEqual(sale.status_code, 200, sale.get_json())
        self.assertEqual(sale.get_json()["payment_status"], "success")
        summary = self.admin_client.get("/api/v1/bumm/overview")
        self.assertEqual(summary.status_code, 200, summary.get_json())
        unit_summary = next(row for row in summary.get_json()["units"] if row["id"] == self.unit_id)
        self.assertEqual(unit_summary["sales_minor"], 10000)
        self.assertEqual(unit_summary["today_sales_minor"], 10000)

        csrf = self.login(self.admin_client, self.admin_email, "admin-secret")
        settlement = self.post(self.admin_client, csrf, f"/api/v1/bumm/units/{self.unit_id}/settlements", {"amount_minor": 10000}, key="settle-idem-1")
        self.assertEqual(settlement.status_code, 201, settlement.get_json())
        repeated = self.post(self.admin_client, csrf, f"/api/v1/bumm/units/{self.unit_id}/settlements", {"amount_minor": 10000}, key="settle-idem-1")
        self.assertEqual(repeated.status_code, 201, repeated.get_json())
        self.assertEqual(repeated.get_json()["id"], settlement.get_json()["id"])

        founder_csrf = self.login(self.founder_client, self.founder_email, "founder-secret")
        request_id = settlement.get_json()["id"]
        approved = self.post(self.founder_client, founder_csrf, f"/api/v1/bumm/settlements/{request_id}/approve", {"note": "Verified"})
        self.assertEqual(approved.status_code, 200, approved.get_json())
        paid = self.post(self.founder_client, founder_csrf, f"/api/v1/bumm/settlements/{request_id}/pay", {"payment_reference": "BANK-TRANSFER-100"})
        self.assertEqual(paid.status_code, 200, paid.get_json())
        duplicate_pay = self.post(self.founder_client, founder_csrf, f"/api/v1/bumm/settlements/{request_id}/pay", {"payment_reference": "BANK-TRANSFER-100"})
        self.assertEqual(duplicate_pay.status_code, 409)

        with app_module.app.app_context():
            from database import JournalEntry, JournalLine, SettlementRequest
            from sqlalchemy import select
            record = db.session.get(SettlementRequest, request_id)
            self.assertEqual(record.status, "paid")
            journal = db.session.get(JournalEntry, record.journal_entry_id)
            lines = db.session.execute(select(JournalLine).where(JournalLine.journal_entry_id == journal.id)).scalars().all()
            self.assertEqual(journal.status, "posted")
            self.assertEqual(sum(row.debit_minor for row in lines), 10000)
            self.assertEqual(sum(row.credit_minor for row in lines), 10000)
        self.assertEqual(self.admin_client.get(f"/api/v1/bumm/units/{self.unit_id}/settlements").status_code, 200)

    def test_school_admin_can_provision_relational_student_and_zero_balance_wallet(self):
        admin_csrf = self.login(self.admin_client, self.admin_email, "admin-secret")
        response = self.post(self.admin_client, admin_csrf, "/api/v1/admin/students", {
            "student_number": "NEW-001", "full_name": "Siswa Relasional", "class_name": "VII A",
            "email": "siswa.rel@example.test", "password": "Secure-First-Login-2026",
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        new_student_id = response.get_json()["student"]["id"]
        self.assertEqual(response.get_json()["student"]["wallet_balance_minor"], 0)
        self.assertEqual(response.get_json()["login_email"], "siswa.rel@example.test")
        duplicate = self.post(self.admin_client, admin_csrf, "/api/v1/admin/students", {
            "student_number": "NEW-002", "full_name": "Duplikat", "class_name": "VII A",
            "email": "siswa.rel@example.test", "password": "Secure-First-Login-2026",
        })
        self.assertEqual(duplicate.status_code, 409)
        with app_module.app.app_context():
            from database import Student as StudentModel, StudentAccount, Wallet as WalletModel
            from sqlalchemy import select
            student = db.session.get(StudentModel, new_student_id)
            self.assertEqual(student.class_name, "VII A")
            account = db.session.execute(select(StudentAccount).where(StudentAccount.student_id == student.id)).scalar_one()
            wallet = db.session.execute(select(WalletModel).where(WalletModel.student_id == student.id)).scalar_one()
            self.assertEqual(account.relationship, "student")
            self.assertEqual(wallet.balance_minor, 0)
            self.assertEqual((wallet.daily_limit_minor, wallet.weekly_limit_minor, wallet.per_transaction_limit_minor), (15000, 85000, 15000))
        student_client = app_module.app.test_client()
        student_csrf = student_client.get("/api/v1/session").get_json()["csrf_token"]
        login = student_client.post("/api/v1/session", json={"email":"siswa.rel@example.test", "password":"Secure-First-Login-2026", "school_id":self.school_id}, headers={"X-CSRF-Token":student_csrf})
        self.assertEqual(login.status_code, 200, login.get_json())
        self.assertEqual(student_client.get("/api/v1/wallet").status_code, 200)

    def test_rfid_admin_enrollment_and_simulator_purchase_use_school_scoped_card_pin(self):
        app_module.app.config["RFID_UID_HMAC_KEY"] = "test-only-key-that-is-long-enough-for-rfid"
        admin_csrf = self.login(self.admin_client, self.admin_email, "admin-secret")
        enrolled = self.post(self.admin_client, admin_csrf, "/api/v1/admin/rfid-cards", {
            "student_id": self.student_id, "uid": "04:A1:B2:C3:D4:E5:F6", "pin": "123456", "label": "Kartu siswa",
        })
        self.assertEqual(enrolled.status_code, 201, enrolled.get_json())
        self.assertNotIn("uid", enrolled.get_json()["card"])
        duplicate = self.post(self.admin_client, admin_csrf, "/api/v1/admin/rfid-cards", {
            "student_id": self.student_id, "uid": "04A1B2C3D4E5F6", "pin": "123456",
        })
        self.assertEqual(duplicate.status_code, 409)
        product = self.post(self.admin_client, admin_csrf, f"/api/v1/bumm/units/{self.unit_id}/products", {
            "sku": "RFID-ITEM", "name": "Buku RFID", "unit_price_minor": 5000, "stock_quantity": 2,
        })
        self.assertEqual(product.status_code, 201, product.get_json())
        cashier_csrf = self.login(self.cashier_client, self.cashier_email, "cashier-secret")
        purchase = self.post(self.cashier_client, cashier_csrf, "/api/v1/pos/purchases", {
            "business_unit_id": self.unit_id, "rfid_uid": "04A1B2C3D4E5F6", "rfid_pin": "123456",
            "student_id": "attacker-supplied-id", "items": [{"product_id": product.get_json()["id"], "quantity": 1}],
        }, key="rfid-sale-1")
        self.assertEqual(purchase.status_code, 200, purchase.get_json())
        self.assertEqual(purchase.get_json()["payment_status"], "success")
        with app_module.app.app_context():
            from database import RFIDCard, SalesTransaction
            sale = db.session.get(SalesTransaction, purchase.get_json()["sales_transaction_id"])
            card = db.session.get(RFIDCard, enrolled.get_json()["card"]["id"])
            self.assertEqual(sale.rfid_card_id, card.id)
            self.assertEqual(card.last_used_at is not None, True)
        blocked = self.post(self.admin_client, admin_csrf, f"/api/v1/admin/rfid-cards/{enrolled.get_json()['card']['id']}/status", {"action": "block"})
        self.assertEqual(blocked.status_code, 200, blocked.get_json())
        replay = self.post(self.cashier_client, cashier_csrf, "/api/v1/pos/purchases", {
            "business_unit_id": self.unit_id, "rfid_uid": "04A1B2C3D4E5F6", "rfid_pin": "123456",
            "items": [{"product_id": product.get_json()["id"], "quantity": 1}],
        }, key="rfid-sale-2")
        self.assertEqual(replay.status_code, 401)

    def test_wallet_limits_are_tenant_scoped_and_audited(self):
        csrf = self.login(self.admin_client, self.admin_email, "admin-secret")
        read = self.admin_client.get("/api/v1/bumm/wallet-limits?student_number=BUMM-1")
        self.assertEqual(read.status_code, 200, read.get_json())
        self.assertEqual(read.get_json()["student_name"], "Siswa BUMM")
        update = self.post(self.admin_client, csrf, "/api/v1/bumm/wallet-limits", {
            "student_number": "BUMM-1", "daily_limit_minor": 25000,
            "weekly_limit_minor": 90000, "per_transaction_limit_minor": 12000,
        })
        self.assertEqual(update.status_code, 200, update.get_json())
        again = self.admin_client.get("/api/v1/bumm/wallet-limits?student_number=BUMM-1").get_json()
        self.assertEqual(again["daily_limit_minor"], 25000)
        self.assertEqual(len(again["history"]), 1)
        self.assertEqual(again["history"][0]["new"]["weekly_limit_minor"], 90000)
        bad = self.post(self.admin_client, csrf, "/api/v1/bumm/wallet-limits", {
            "student_number": "BUMM-1", "daily_limit_minor": 1.5,
            "weekly_limit_minor": 0, "per_transaction_limit_minor": 0,
        })
        self.assertEqual(bad.status_code, 400)

    def test_full_refund_is_idempotent_and_posts_wallet_stock_and_balanced_journal(self):
        admin_csrf = self.login(self.admin_client, self.admin_email, "admin-secret")
        product = self.post(self.admin_client, admin_csrf, f"/api/v1/bumm/units/{self.unit_id}/products", {
            "sku": "REFUND-1", "name": "Buku", "unit_price_minor": 5000, "stock_quantity": 3,
        })
        self.assertEqual(product.status_code, 201, product.get_json())
        cashier_csrf = self.login(self.cashier_client, self.cashier_email, "cashier-secret")
        sale = self.post(self.cashier_client, cashier_csrf, "/api/v1/pos/purchases", {
            "business_unit_id": self.unit_id, "student_id": self.student_id,
            "items": [{"product_id": product.get_json()["id"], "quantity": 2}],
        }, key="refund-sale-1")
        self.assertEqual(sale.status_code, 200, sale.get_json())
        sale_id = sale.get_json()["sales_transaction_id"]
        refund = self.post(self.admin_client, admin_csrf, f"/api/v1/bumm/sales/{sale_id}/refund", {"reason": "Produk tidak sesuai"}, key="refund-once-1")
        self.assertEqual(refund.status_code, 201, refund.get_json())
        repeated = self.post(self.admin_client, admin_csrf, f"/api/v1/bumm/sales/{sale_id}/refund", {"reason": "Produk tidak sesuai"}, key="refund-once-1")
        self.assertEqual(repeated.status_code, 201, repeated.get_json())
        self.assertEqual(repeated.get_json()["id"], refund.get_json()["id"])
        second_refund = self.post(self.admin_client, admin_csrf, f"/api/v1/bumm/sales/{sale_id}/refund", {"reason": "Percobaan kedua"}, key="refund-once-2")
        self.assertEqual(second_refund.status_code, 409)
        receipt = self.admin_client.get(f"/bumm/receipt/{sale_id}")
        self.assertEqual(receipt.status_code, 200)
        self.assertIn(b"Cetak / Simpan PDF", receipt.data)
        self.assertIn(b"Refund penuh", receipt.data)
        with app_module.app.app_context():
            from database import InventoryMovement, JournalEntry, JournalLine, Product as ProductModel, SaleRefund, Wallet as WalletModel, WalletTransaction
            from sqlalchemy import select
            product_row = db.session.get(ProductModel, product.get_json()["id"])
            wallet = db.session.execute(select(WalletModel).where(WalletModel.student_id == self.student_id)).scalar_one()
            self.assertEqual(product_row.stock_quantity, 3)
            self.assertEqual(wallet.balance_minor, 50000)
            transactions = db.session.execute(select(WalletTransaction).where(WalletTransaction.kind == "refund")).scalars().all()
            self.assertEqual(len(transactions), 1)
            refund_row = db.session.get(SaleRefund, refund.get_json()["id"])
            journal = db.session.get(JournalEntry, refund_row.journal_entry_id)
            lines = db.session.execute(select(JournalLine).where(JournalLine.journal_entry_id == journal.id)).scalars().all()
            self.assertEqual(sum(line.debit_minor for line in lines), 10000)
            self.assertEqual(sum(line.credit_minor for line in lines), 10000)
            self.assertEqual(journal.status, "posted")
            self.assertEqual(db.session.execute(select(InventoryMovement).where(InventoryMovement.reason == "return")).scalars().one().quantity_delta, 2)
        summary = self.admin_client.get("/api/v1/bumm/overview").get_json()
        unit_summary = next(row for row in summary["units"] if row["id"] == self.unit_id)
        self.assertEqual(unit_summary["sales_minor"], 0)

    def test_foundation_analytics_are_limited_to_member_organization(self):
        self.login(self.founder_client, self.founder_email, "founder-secret")
        response = self.founder_client.get("/api/v1/bumm/foundation/overview")
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()
        self.assertEqual(data["organization"]["id"], self.org_id)
        self.assertEqual([school["id"] for school in data["schools"]], [self.school_id])
        self.login(self.cashier_client, self.cashier_email, "cashier-secret")
        no_access = self.cashier_client.get("/api/v1/bumm/foundation/overview")
        self.assertEqual(no_access.status_code, 403)

    def test_settlement_requires_member_and_never_exceeds_unsettled_sales(self):
        csrf = self.login(self.admin_client, self.admin_email, "admin-secret")
        missing_sales = self.post(self.admin_client, csrf, f"/api/v1/bumm/units/{self.unit_id}/settlements", {"amount_minor": 1}, key="no-sales")
        self.assertEqual(missing_sales.status_code, 409)
        outsider = app_module.app.test_client()
        outsider_csrf = self.login(outsider, self.founder_email, "founder-secret")
        denied = self.post(outsider, outsider_csrf, f"/api/v1/bumm/units/{self.unit_id}/settlements", {"amount_minor": 1}, key="founder-request")
        self.assertEqual(denied.status_code, 403)


if __name__ == "__main__":
    unittest.main()
