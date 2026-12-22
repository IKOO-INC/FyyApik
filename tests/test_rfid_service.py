import unittest
from uuid import uuid4

from flask import Flask
from sqlalchemy import event, select
from database import Organization, RFIDCard, RFIDCardEvent, School, Student, User, db
from rfid_service import (
    RFIDConflict, RFIDInvalid, RFIDLocked, RFIDNotFound,
    authenticate_card, create_card, uid_digest, update_card_status,
)


class RFIDCardServiceTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(f"rfid-test-{uuid4()}")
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
            org = Organization(name="RFID Foundation", slug=f"rfid-org-{uuid4().hex[:8]}")
            db.session.add(org)
            db.session.flush()
            self.school = School(organization_id=org.id, name="RFID School", slug=f"rfid-school-{uuid4().hex[:8]}")
            self.other_school = School(organization_id=org.id, name="Other School", slug=f"other-{uuid4().hex[:8]}")
            self.actor = User(email=f"admin-{uuid4().hex}@example.test", full_name="Admin", password_hash="test")
            db.session.add_all([self.school, self.other_school, self.actor])
            db.session.flush()
            self.student = Student(school_id=self.school.id, student_number="RFID-1", full_name="Siswa RFID")
            self.foreign_student = Student(school_id=self.other_school.id, student_number="RFID-X", full_name="Siswa Lain")
            db.session.add_all([self.student, self.foreign_student])
            db.session.commit()
            self.school_id = self.school.id
            self.other_school_id = self.other_school.id
            self.student_id = self.student.id
            self.actor_id = self.actor.id
            self.foreign_student_id = self.foreign_student.id
            self.secret = "test-only-rfid-hmac-secret-key-value"

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()

    def issue(self, uid="04:A1:B2:C3:D4:E5:F6", pin="123456", **kwargs):
        return create_card(
            school_id=kwargs.pop("school_id", self.school_id),
            student_id=kwargs.pop("student_id", self.student_id),
            uid=uid, pin=pin, actor_user_id=self.actor_id,
            secret=self.secret, **kwargs,
        )

    def test_card_stores_hmac_and_pin_hash_only_and_authenticates(self):
        with self.app.app_context():
            card = self.issue(label="Kartu utama")
            self.assertNotEqual(card.uid_digest, "04A1B2C3D4E5F6")
            self.assertNotEqual(card.pin_hash, "123456")
            self.assertEqual(card.uid_digest, uid_digest("04a1-b2c3-d4e5-f6", self.secret))
            self.assertEqual(authenticate_card(
                school_id=self.school_id, uid="04A1B2C3D4E5F6", pin="123456",
                actor_user_id=self.actor_id, secret=self.secret,
            ), (card.id, self.student_id))
            db.session.expire_all()
            events = db.session.execute(select(RFIDCardEvent).where(RFIDCardEvent.rfid_card_id == card.id)).scalars().all()
            self.assertEqual([e.action for e in events], ["issued"])
            self.assertNotIn("04A1B2C3D4E5F6", events[0].note)

    def test_duplicate_and_cross_school_card_enrollment_are_rejected(self):
        with self.app.app_context():
            self.issue()
            with self.assertRaises(RFIDConflict):
                self.issue(uid="04A1B2C3D4E5F6")
            with self.assertRaises(RFIDNotFound):
                self.issue(uid="04112233445566", school_id=self.school_id, student_id=self.foreign_student_id)
            other_card = self.issue(uid="04112233445566", school_id=self.other_school_id, student_id=self.foreign_student_id)
            self.assertEqual(other_card.school_id, self.other_school_id)

    def test_pin_failures_lock_card_and_revocation_is_permanent(self):
        with self.app.app_context():
            card = self.issue()
            for _ in range(4):
                with self.assertRaises(RFIDInvalid):
                    authenticate_card(school_id=self.school_id, uid="04A1B2C3D4E5F6", pin="000000", actor_user_id=self.actor_id, secret=self.secret)
            with self.assertRaises(RFIDLocked):
                authenticate_card(school_id=self.school_id, uid="04A1B2C3D4E5F6", pin="000000", actor_user_id=self.actor_id, secret=self.secret)
            db.session.expire_all()
            current = db.session.get(RFIDCard, card.id)
            self.assertEqual(current.failed_pin_attempts, 5)
            self.assertEqual(current.status, "active")
            self.assertEqual(update_card_status(school_id=self.school_id, card_id=card.id, actor_user_id=self.actor_id, action="revoke", note="hilang"), "revoked")
            with self.assertRaises(RFIDConflict):
                update_card_status(school_id=self.school_id, card_id=card.id, actor_user_id=self.actor_id, action="unblock")
            with self.assertRaises(RFIDInvalid):
                authenticate_card(school_id=self.school_id, uid="04A1B2C3D4E5F6", pin="123456", actor_user_id=self.actor_id, secret=self.secret)

    def test_uid_and_pin_validation_and_wrong_school_lookup(self):
        with self.app.app_context():
            with self.assertRaises(RFIDInvalid):
                self.issue(uid="not-a-uid")
            with self.assertRaises(RFIDInvalid):
                self.issue(pin="123")
            card = self.issue()
            with self.assertRaises(RFIDInvalid):
                authenticate_card(school_id=self.other_school_id, uid="04A1B2C3D4E5F6", pin="123456", actor_user_id=self.actor_id, secret=self.secret)
            with self.assertRaises(RFIDNotFound):
                update_card_status(school_id=self.other_school_id, card_id=card.id, actor_user_id=self.actor_id, action="block")

    def test_card_audit_events_cannot_be_mutated_or_deleted(self):
        with self.app.app_context():
            card = self.issue()
            event_row = db.session.execute(select(RFIDCardEvent).where(RFIDCardEvent.rfid_card_id == card.id)).scalar_one()
            event_row.note = "tampered"
            with self.assertRaises(ValueError):
                db.session.flush()
            db.session.rollback()
            event_row = db.session.get(RFIDCardEvent, event_row.id)
            db.session.delete(event_row)
            with self.assertRaises(ValueError):
                db.session.flush()


if __name__ == "__main__":
    unittest.main()
