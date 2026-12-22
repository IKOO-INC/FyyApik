import unittest
from uuid import uuid4

from flask import Flask
from sqlalchemy import event, select
from sqlalchemy.exc import IntegrityError

from database import (
    BusinessUnit,
    BusinessUnitMembership,
    InventoryMovement,
    JournalEntry,
    JournalLine,
    Organization,
    Product,
    PurchaseAttempt,
    SalesItem,
    SalesTransaction,
    School,
    Student,
    User,
    Wallet,
    WalletTransaction,
    db,
)
from pos_service import POSConflict, POSForbidden, POSNotFound, create_purchase
from wallet_service import initialize_school_ledger


class CashlessPOSServiceTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(f"pos-test-{uuid4()}")
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI="sqlite://", SQLALCHEMY_TRACK_MODIFICATIONS=False)
        db.init_app(self.app)
        with self.app.app_context():
            engine = db.engines[None]

            @event.listens_for(engine, "connect")
            def enable_sqlite_foreign_keys(connection, _record):
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

            db.create_all()
            org = Organization(name="Yayasan POS", slug=f"pos-org-{uuid4().hex[:8]}")
            db.session.add(org)
            db.session.flush()
            school = School(organization_id=org.id, name="Sekolah POS", slug=f"pos-school-{uuid4().hex[:8]}")
            cashier = User(email=f"cashier-{uuid4().hex}@test.invalid", full_name="Kasir POS", password_hash="test")
            outsider = User(email=f"outsider-{uuid4().hex}@test.invalid", full_name="Kasir Lain", password_hash="test")
            db.session.add_all([school, cashier, outsider])
            db.session.flush()
            student = Student(school_id=school.id, student_number="POS-001", full_name="Siswa POS")
            db.session.add(student)
            db.session.flush()
            canteen = BusinessUnit(organization_id=org.id, school_id=school.id, name="Kantin", slug="kantin", pos_mode="canteen")
            retail = BusinessUnit(organization_id=org.id, school_id=school.id, name="Koperasi", slug="koperasi", pos_mode="retail")
            db.session.add_all([canteen, retail])
            db.session.flush()
            db.session.add_all([
                BusinessUnitMembership(school_id=school.id, business_unit_id=canteen.id, user_id=cashier.id, role="cashier"),
                BusinessUnitMembership(school_id=school.id, business_unit_id=retail.id, user_id=cashier.id, role="cashier"),
                Wallet(school_id=school.id, student_id=student.id, balance_minor=100_000, daily_limit_minor=50_000, per_transaction_limit_minor=25_000),
            ])
            db.session.commit()
            initialize_school_ledger(school.id)
            self.organization_id = org.id
            self.school_id = school.id
            self.student_id = student.id
            self.cashier_id = cashier.id
            self.outsider_id = outsider.id
            self.canteen_id = canteen.id
            self.retail_id = retail.id
            self.wallet_id = db.session.execute(select(Wallet.id).where(Wallet.student_id == student.id)).scalar_one()
            self.product_id = str(uuid4())
            db.session.add(Product(
                id=self.product_id,
                school_id=school.id,
                business_unit_id=retail.id,
                sku="BOOK-1",
                barcode="8990001",
                name="Buku Tulis",
                unit_price_minor=7_500,
                stock_quantity=5,
            ))
            db.session.commit()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def purchase(self, key, **kwargs):
        return create_purchase(
            school_id=self.school_id,
            business_unit_id=kwargs.pop("business_unit_id", self.canteen_id),
            student_id=kwargs.pop("student_id", self.student_id),
            cashier_user_id=kwargs.pop("cashier_user_id", self.cashier_id),
            idempotency_key=key,
            **kwargs,
        )

    def test_canteen_purchase_posts_wallet_merchant_ledger_and_is_idempotent(self):
        with self.app.app_context():
            attempt = self.purchase("canteen-001", amount_minor=12_000, device_reference="SIM-READER-1")
            self.assertEqual(attempt.status, "authorized")
            self.assertIsNone(attempt.rejection_reason)
            sale_id = attempt.sales_transaction_id
            repeated = self.purchase("canteen-001", amount_minor=12_000)
            self.assertEqual(repeated.id, attempt.id)
            self.assertEqual(repeated.sales_transaction_id, sale_id)
            with self.assertRaises(POSConflict):
                self.purchase("canteen-001", amount_minor=12_001)

            db.session.remove()
            wallet = db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one()
            self.assertEqual(wallet.balance_minor, 88_000)
            sales = db.session.execute(select(SalesTransaction)).scalars().all()
            self.assertEqual(len(sales), 1)
            self.assertEqual(sales[0].amount_minor, 12_000)
            self.assertEqual(sales[0].pos_mode, "canteen")
            wallet_transactions = db.session.execute(select(WalletTransaction)).scalars().all()
            self.assertEqual(len(wallet_transactions), 1)
            self.assertEqual(wallet_transactions[0].source, "pos_simulator")
            journal = db.session.execute(select(JournalEntry).where(JournalEntry.reference == sales[0].reference)).scalar_one()
            lines = db.session.execute(select(JournalLine).where(JournalLine.journal_entry_id == journal.id)).scalars().all()
            self.assertEqual(sum(line.debit_minor for line in lines), 12_000)
            self.assertEqual(sum(line.credit_minor for line in lines), 12_000)
            self.assertEqual({line.account.code for line in lines}, {"2100", "2300"})
            self.assertEqual(db.session.execute(select(PurchaseAttempt)).scalars().all().__len__(), 1)
            sales[0].amount_minor = 1
            with self.assertRaises(ValueError):
                db.session.commit()
            db.session.rollback()

    def test_limit_rejections_are_audited_without_wallet_or_ledger_effects(self):
        with self.app.app_context():
            wallet = db.session.get(Wallet, self.wallet_id)
            wallet.daily_limit_minor = 40_000
            db.session.commit()
            first = self.purchase("limit-first", amount_minor=20_000)
            self.assertEqual(first.status, "authorized")
            second = self.purchase("limit-daily", amount_minor=25_000)
            self.assertEqual(second.status, "rejected")
            self.assertEqual(second.rejection_reason, "daily_limit_exceeded")
            third = self.purchase("limit-single", amount_minor=26_000)
            self.assertEqual(third.status, "rejected")
            self.assertEqual(third.rejection_reason, "transaction_limit_exceeded")
            db.session.remove()
            wallet = db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one()
            self.assertEqual(wallet.balance_minor, 80_000)
            self.assertEqual(db.session.execute(select(SalesTransaction)).scalars().all().__len__(), 1)
            self.assertEqual(db.session.execute(select(WalletTransaction)).scalars().all().__len__(), 1)
            rejected = db.session.execute(select(PurchaseAttempt).where(PurchaseAttempt.status == "rejected")).scalars().all()
            self.assertEqual({row.rejection_reason for row in rejected}, {"daily_limit_exceeded", "transaction_limit_exceeded"})

    def test_weekly_limit_is_enforced_and_rejection_is_audited_without_debit(self):
        with self.app.app_context():
            wallet = db.session.get(Wallet, self.wallet_id)
            wallet.daily_limit_minor = 50_000
            wallet.weekly_limit_minor = 25_000
            wallet.per_transaction_limit_minor = 25_000
            db.session.commit()
            first = self.purchase("weekly-first", amount_minor=20_000)
            self.assertEqual(first.status, "authorized")
            second = self.purchase("weekly-over", amount_minor=10_000)
            self.assertEqual(second.status, "rejected")
            self.assertEqual(second.rejection_reason, "weekly_limit_exceeded")
            self.assertEqual(second.weekly_remaining_minor, 5_000)
            db.session.remove()
            self.assertEqual(db.session.get(Wallet, self.wallet_id).balance_minor, 80_000)
            self.assertEqual(db.session.execute(select(SalesTransaction)).scalars().all().__len__(), 1)
            self.assertEqual(db.session.execute(select(WalletTransaction)).scalars().all().__len__(), 1)

    def test_insufficient_balance_is_recorded_but_not_posted(self):
        with self.app.app_context():
            wallet = db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one()
            wallet.balance_minor = 5_000
            db.session.commit()
            attempt = self.purchase("too-expensive", amount_minor=6_000)
            self.assertEqual(attempt.status, "rejected")
            self.assertEqual(attempt.rejection_reason, "insufficient_balance")
            db.session.remove()
            wallet = db.session.execute(select(Wallet).where(Wallet.id == self.wallet_id)).scalar_one()
            self.assertEqual(wallet.balance_minor, 5_000)
            self.assertEqual(db.session.execute(select(SalesTransaction)).scalars().all(), [])
            self.assertEqual(db.session.execute(select(WalletTransaction)).scalars().all(), [])
            self.assertEqual(db.session.execute(select(JournalEntry)).scalars().all(), [])

    def test_retail_uses_server_price_updates_stock_and_ignores_client_total(self):
        with self.app.app_context():
            attempt = self.purchase(
                "retail-one",
                business_unit_id=self.retail_id,
                items=[{"product_id": self.product_id, "quantity": 2}],
            )
            self.assertEqual(attempt.status, "authorized")
            self.assertEqual(attempt.amount_minor, 15_000)
            db.session.remove()
            product = db.session.get(Product, self.product_id)
            self.assertEqual(product.stock_quantity, 3)
            sale = db.session.execute(select(SalesTransaction)).scalar_one()
            self.assertEqual(sale.amount_minor, 15_000)
            item = db.session.execute(select(SalesItem)).scalar_one()
            self.assertEqual((item.quantity, item.unit_price_minor, item.subtotal_minor), (2, 7_500, 15_000))
            movement = db.session.execute(select(InventoryMovement)).scalar_one()
            self.assertEqual(movement.quantity_delta, -2)

    def test_stock_rejection_does_not_debit_wallet_or_reduce_inventory(self):
        with self.app.app_context():
            attempt = self.purchase(
                "retail-out-of-stock",
                business_unit_id=self.retail_id,
                items=[{"product_id": self.product_id, "quantity": 6}],
            )
            self.assertEqual(attempt.status, "rejected")
            self.assertEqual(attempt.rejection_reason, "insufficient_stock")
            db.session.remove()
            self.assertEqual(db.session.get(Product, self.product_id).stock_quantity, 5)
            self.assertEqual(db.session.execute(select(SalesTransaction)).scalars().all(), [])
            self.assertEqual(db.session.execute(select(WalletTransaction)).scalars().all(), [])

    def test_unit_membership_and_school_scope_are_enforced(self):
        with self.app.app_context():
            with self.assertRaises(POSForbidden):
                self.purchase("outsider", amount_minor=1_000, cashier_user_id=self.outsider_id)
            other_org = Organization(name="Tenant B", slug=f"other-{uuid4().hex[:8]}")
            db.session.add(other_org)
            db.session.flush()
            other_school = School(organization_id=other_org.id, name="School B", slug=f"other-school-{uuid4().hex[:8]}")
            db.session.add(other_school)
            db.session.commit()
            with self.assertRaises(POSNotFound):
                create_purchase(
                    school_id=other_school.id,
                    business_unit_id=self.canteen_id,
                    student_id=self.student_id,
                    cashier_user_id=self.cashier_id,
                    idempotency_key="cross-tenant",
                    amount_minor=1_000,
                )

    def test_database_rejects_business_unit_crossed_foundation_reference(self):
        with self.app.app_context():
            other_org = Organization(name="Wrong Foundation", slug=f"wrong-{uuid4().hex[:8]}")
            db.session.add(other_org)
            db.session.flush()
            forged = BusinessUnit(
                organization_id=other_org.id,
                school_id=self.school_id,
                name="Cross-tenant unit",
                slug=f"cross-{uuid4().hex[:8]}",
            )
            db.session.add(forged)
            with self.assertRaises(IntegrityError):
                db.session.commit()
            db.session.rollback()

    def test_frozen_wallet_reason_is_distinct_and_no_financial_effect_occurs(self):
        with self.app.app_context():
            wallet = db.session.get(Wallet, self.wallet_id)
            wallet.status = "frozen"
            db.session.commit()
            attempt = self.purchase("frozen-wallet", amount_minor=1_000)
            self.assertEqual(attempt.status, "rejected")
            self.assertEqual(attempt.rejection_reason, "wallet_frozen")
            self.assertEqual(db.session.execute(select(SalesTransaction)).scalars().all(), [])
            self.assertEqual(db.session.execute(select(WalletTransaction)).scalars().all(), [])


if __name__ == "__main__":
    unittest.main()
