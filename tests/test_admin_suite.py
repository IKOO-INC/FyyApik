import copy
import unittest

from admin_suite import AdminFeatureError, apply_admin_operation


class AdminSuiteWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "students": [
                {"id": "S1", "name": "Alya", "class": "VII A", "status": "Aktif", "balance": 50000,
                 "savings_balance": 12000, "daily_limit": 30000, "weekly_limit": 80000, "per_transaction_limit": 20000},
                {"id": "S2", "name": "Bima", "class": "VII A", "status": "Aktif", "balance": 30000,
                 "savings_balance": 0, "daily_limit": 30000, "weekly_limit": 80000, "per_transaction_limit": 20000},
            ],
            "users": [{"id": "U1", "username": "alya", "display_name": "Alya", "role": "nasabah", "password_hash": "old", "session_version": 0}],
            "transactions": [], "savings_transactions": [], "admin_audit_log": [],
        }

    def apply(self, module, action, payload):
        return apply_admin_operation(self.state, actor="Admin Uji", module=module, action=action, payload=payload)

    def test_configuration_academic_setup_promotion_and_published_report(self):
        result = self.apply("configuration", "save", {
            "institution_code": "FYY-01", "institution_name": "Sekolah Uji", "leader_name": "Kepala Uji",
            "address": "Jalan Uji", "academic_year": "2026/2027", "whatsapp_number": "+628123456789",
            "logo_path": "",
        })
        self.assertEqual(result["config"]["institution_name"], "Sekolah Uji")
        year = self.apply("academic", "year", {"label": "2026/2027", "active": True})
        self.assertEqual(year["record"]["status"], "active")
        self.apply("academic", "class", {"name": "VII A", "level": "VII", "academic_year": "2026/2027"})
        self.apply("academic", "subject", {"name": "Matematika", "code": "MTK", "academic_year": "2026/2027"})
        grade = self.apply("academic", "grade", {"student_id": "S1", "subject": "Matematika", "term": "Ganjil", "score": "88.5"})["record"]
        self.assertEqual(grade["status"], "draft")
        self.apply("academic", "publish_grade", {"grade_id": grade["id"]})
        with self.assertRaises(AdminFeatureError):
            self.apply("academic", "publish_grade", {"grade_id": grade["id"]})
        self.apply("academic", "promotion", {"current_class": "VII A", "target_class": "VIII A", "academic_year": "2027/2028"})
        self.assertEqual([s["class"] for s in self.state["students"]], ["VIII A", "VIII A"])
        self.assertEqual(self.state["students"][0]["class_history"][0]["from"], "VII A")
        self.assertTrue(any(a["action"] == "students.promoted" for a in self.state["admin_audit_log"]))

    def test_manual_attendance_is_idempotency_guarded_and_reports_real_records(self):
        attendance = self.apply("attendance", "record", {
            "student_id": "S1", "date": "2026-12-21", "kind": "hadir", "check_in": "07:15",
        })["record"]
        self.assertEqual(attendance["source"], "manual")
        with self.assertRaises(AdminFeatureError):
            self.apply("attendance", "record", {"student_id": "S1", "date": "2026-12-21", "kind": "izin"})
        self.apply("attendance", "shift", {"name": "Pagi", "start_time": "07:00", "end_time": "15:00", "target": "siswa"})
        self.assertEqual(len(self.state["attendance_records"]), 1)
        self.assertEqual(len(self.state["attendance_shifts"]), 1)

    def test_wallet_batch_all_or_nothing_limit_audit_and_idempotency(self):
        before = copy.deepcopy(self.state)
        with self.assertRaises(AdminFeatureError):
            self.apply("wallet", "bulk", {"class_name": "VII A", "kind": "tarik", "amount": 40000, "idempotency_key": "batch-too-large"})
        self.assertEqual([s["balance"] for s in self.state["students"]], [s["balance"] for s in before["students"]])
        result = self.apply("wallet", "bulk", {"class_name": "VII A", "kind": "setor", "amount": 5000, "idempotency_key": "batch-one"})
        self.assertEqual(result["count"], 2)
        replay = self.apply("wallet", "bulk", {"class_name": "VII A", "kind": "setor", "amount": 5000, "idempotency_key": "batch-one"})
        self.assertTrue(replay["duplicate"])
        self.assertEqual(self.state["students"][0]["balance"], 55000)
        self.apply("wallet", "limit", {"student_id": "S1", "daily_limit": 20000, "weekly_limit": 60000, "per_transaction_limit": 10000})
        self.assertEqual(self.state["wallet_limit_audit"][0]["after"]["daily_limit"], 20000)
        with self.assertRaises(AdminFeatureError):
            self.apply("wallet", "transaction", {"student_id": "S1", "kind": "tarik", "amount": 11000, "idempotency_key": "withdraw-over-limit"})
        self.assertEqual(self.state["students"][0]["balance"], 55000)

    def test_admin_expenses_are_atomic_idempotent_and_reconciliation_records_variance(self):
        account = self.apply("finance", "account", {"code": "KAS-001", "name": "Kas Utama", "kind": "cash", "opening_balance": 20000})["record"]
        payload = {"account_id": account["id"], "category": "ATK", "beneficiary": "Toko Uji", "amount": 7000,
                   "reference": "NOTA-001", "description": "Pembelian alat tulis", "idempotency_key": "expense-1"}
        first = self.apply("finance", "expense", payload)
        self.assertEqual(first["record"]["balance_after"], 13000)
        duplicate = self.apply("finance", "expense", payload)
        self.assertTrue(duplicate["duplicate"])
        with self.assertRaises(AdminFeatureError):
            self.apply("finance", "expense", {**payload, "amount": 15000, "idempotency_key": "expense-too-large"})
        self.assertEqual(self.state["financial_accounts"][0]["balance"], 13000)
        reconciliation = self.apply("finance", "reconcile", {"account_id": account["id"], "date": "2026-12-21", "statement_balance": 12500, "note": "Perlu cek bukti"})["record"]
        self.assertEqual(reconciliation["variance"], -500)
        self.assertEqual(reconciliation["status"], "variance_review_required")

    def test_savings_staff_user_and_cash_workflows_are_audited(self):
        self.apply("wallet", "savings", {"student_id": "S1", "kind": "setor", "amount": 5000, "idempotency_key": "savings-1"})
        self.assertEqual(self.state["students"][0]["savings_balance"], 17000)
        with self.assertRaises(AdminFeatureError):
            self.apply("wallet", "savings", {"student_id": "S2", "kind": "tarik", "amount": 1000, "idempotency_key": "savings-2"})
        self.apply("staff", "create", {"employee_id": "G-001", "name": "Guru Uji", "role": "guru", "email": "guru@example.test"})
        self.apply("users", "status", {"user_id": "U1", "status": "disabled"})
        self.assertFalse(self.state["users"][0]["active"])
        self.assertEqual(self.state["users"][0]["session_version"], 1)
        with self.assertRaises(AdminFeatureError):
            self.apply("users", "status", {"user_id": "missing", "status": "disabled"})
        opened = self.apply("cash", "open", {"opening_amount": 10000})["record"]
        closed = self.apply("cash", "close", {"actual_amount": 10000})["record"]
        self.assertEqual(opened["id"], closed["id"])
        self.assertEqual(closed["variance"], 0)
        self.assertEqual(len(self.state["admin_audit_log"]), 5)

    def test_library_checkout_return_and_kbm_journal(self):
        book = self.apply("library", "book", {"title": "Belajar Python", "author": "Guru Uji", "isbn": "ISBN-001", "copies": 2})["record"]
        loan = self.apply("library", "loan", {"book_id": book["id"], "student_id": "S1", "due_date": "2026-12-31"})["record"]
        self.assertEqual(self.state["library_books"][0]["available"], 1)
        with self.assertRaises(AdminFeatureError):
            self.apply("library", "loan", {"book_id": book["id"], "student_id": "S1", "due_date": "2026-12-31"})
        self.apply("library", "return", {"loan_id": loan["id"]})
        self.assertEqual(self.state["library_books"][0]["available"], 2)
        self.apply("kbm", "record", {"class_name": "VII A", "teacher": "Guru Uji", "subject": "Matematika", "date": "2026-12-21", "topic": "Pecahan"})
        self.assertEqual(self.state["lesson_records"][0]["topic"], "Pecahan")

    def test_gallery_and_bumm_registry_validate_archive_and_lifecycle(self):
        unit = self.apply("bumm", "unit", {"code": "U-001", "name": "Kantin", "category": "Makanan"})["record"]
        with self.assertRaises(AdminFeatureError):
            self.apply("bumm", "unit", {"code": "u-001", "name": "Duplikat", "category": "Lainnya"})
        cashier = self.apply("staff", "create", {"employee_id": "C-001", "name": "Kasir Uji", "role": "kasir"})["record"]
        assignment = self.apply("bumm", "cashier", {"unit_id": unit["id"], "staff_id": cashier["id"]})["record"]
        self.assertEqual(assignment["staff_name"], "Kasir Uji")
        with self.assertRaises(AdminFeatureError):
            self.apply("bumm", "cashier", {"unit_id": unit["id"], "staff_id": cashier["id"]})
        self.apply("bumm", "unit_status", {"unit_id": unit["id"], "status": "inactive"})
        self.assertEqual(self.state["bumm_units"][0]["status"], "inactive")
        photo = self.apply("gallery", "create", {"title": "Kegiatan", "image_path": "/admin/gallery/image/" + "a" * 32 + ".png", "album": "slider"})["record"]
        self.apply("gallery", "archive", {"gallery_id": photo["id"]})
        self.assertEqual(self.state["gallery"][0]["status"], "archived")
        with self.assertRaises(AdminFeatureError):
            self.apply("gallery", "create", {"title": "Unsafe", "image_path": "https://example.test/pic.png", "album": "slider"})


if __name__ == "__main__":
    unittest.main()
