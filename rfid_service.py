"""Tenant-scoped RFID card lifecycle and simulator authentication.

RFID UIDs are identifiers, never payment secrets. The card PIN is an additional
factor; only a keyed HMAC of the UID and a salted PIN hash are persisted. This
module does not talk to physical reader hardware.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from database import RFIDCard, RFIDCardEvent, Student, db, new_id, utcnow


class RFIDError(Exception):
    pass


class RFIDInvalid(RFIDError):
    pass


class RFIDConflict(RFIDError):
    pass


class RFIDNotFound(RFIDError):
    pass


class RFIDLocked(RFIDError):
    pass


PIN_MAX_ATTEMPTS = 5
PIN_LOCK_MINUTES = 15


def normalize_uid(value: object) -> str:
    """Normalize reader output; accepts an even-length hex UID, 4–16 bytes."""
    if not isinstance(value, str):
        raise RFIDInvalid("RFID UID must be a hexadecimal reader value")
    uid = re.sub(r"[\s:-]", "", value).upper()
    if not 8 <= len(uid) <= 32 or len(uid) % 2 or not re.fullmatch(r"[0-9A-F]+", uid):
        raise RFIDInvalid("RFID UID must contain 8–32 hexadecimal characters (even length)")
    return uid


def uid_digest(value: object, secret: str) -> str:
    if not isinstance(secret, str) or len(secret) < 16:
        raise RFIDInvalid("RFID UID HMAC key is not configured safely")
    uid = normalize_uid(value)
    return hmac.new(secret.encode("utf-8"), uid.encode("ascii"), hashlib.sha256).hexdigest()


def validate_card_pin(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{6,12}", value):
        raise RFIDInvalid("Card PIN must contain 6–12 digits")
    return value


def create_card(*, school_id: str, student_id: str, uid: str, pin: str, actor_user_id: str, secret: str, label: str = "") -> RFIDCard:
    digest = uid_digest(uid, secret)
    pin = validate_card_pin(pin)
    if not isinstance(label, str) or len(label.strip()) > 100:
        raise RFIDInvalid("Card label must be at most 100 characters")
    try:
        with Session(db.engine, expire_on_commit=False) as sql, sql.begin():
            student = sql.execute(select(Student).where(
                Student.school_id == school_id,
                Student.id == student_id,
                Student.status == "active",
            )).scalar_one_or_none()
            if student is None:
                raise RFIDNotFound("Active student not found in the selected school")
            exists = sql.execute(select(RFIDCard.id).where(
                RFIDCard.school_id == school_id,
                RFIDCard.uid_digest == digest,
            )).first()
            if exists:
                raise RFIDConflict("This RFID card is already registered at this school")
            card = RFIDCard(
                id=new_id(), school_id=school_id, student_id=student_id,
                uid_digest=digest, pin_hash=generate_password_hash(pin),
                label=label.strip(), status="active", issued_by_user_id=actor_user_id,
            )
            sql.add(card)
            sql.flush()
            sql.add(RFIDCardEvent(
                school_id=school_id, rfid_card_id=card.id,
                actor_user_id=actor_user_id, action="issued",
                note="RFID card issued; raw UID is not stored.",
            ))
            sql.flush()
            return card
    except IntegrityError:
        raise RFIDConflict("This RFID card is already registered at this school") from None
    except SQLAlchemyError:
        raise RFIDError("Could not securely save RFID card enrollment") from None


def authenticate_card(*, school_id: str, uid: str, pin: str, actor_user_id: str, secret: str) -> tuple[str, str]:
    """Verify a card+PIN and return (card_id, student_id), never the UID."""
    digest = uid_digest(uid, secret)
    pin = validate_card_pin(pin)
    with Session(db.engine, expire_on_commit=False) as sql:
        card = sql.execute(select(RFIDCard).where(
            RFIDCard.school_id == school_id,
            RFIDCard.uid_digest == digest,
        ).with_for_update()).scalar_one_or_none()
        if card is None or card.status != "active":
            raise RFIDInvalid("RFID card or PIN is not valid")
        now = utcnow()
        locked_until = card.locked_until
        if locked_until is not None:
            if locked_until.tzinfo is None:
                locked_until = locked_until.replace(tzinfo=timezone.utc)
            if locked_until > now:
                raise RFIDLocked("Card is temporarily locked after repeated incorrect PIN attempts")
        if not check_password_hash(card.pin_hash, pin):
            card.failed_pin_attempts = min(PIN_MAX_ATTEMPTS, card.failed_pin_attempts + 1)
            note = "RFID card PIN attempt failed."
            if card.failed_pin_attempts >= PIN_MAX_ATTEMPTS:
                card.locked_until = now + timedelta(minutes=PIN_LOCK_MINUTES)
                note = f"Card locked for {PIN_LOCK_MINUTES} minutes after repeated PIN failures."
            sql.add(RFIDCardEvent(
                school_id=school_id, rfid_card_id=card.id,
                actor_user_id=actor_user_id, action="pin_failed", note=note,
            ))
            sql.commit()
            if card.failed_pin_attempts >= PIN_MAX_ATTEMPTS:
                raise RFIDLocked("Card is temporarily locked after repeated incorrect PIN attempts")
            raise RFIDInvalid("RFID card or PIN is not valid")
        card.failed_pin_attempts = 0
        card.locked_until = None
        card.last_used_at = now
        card_id, student_id = card.id, card.student_id
        sql.commit()
        return card_id, student_id


def update_card_status(*, school_id: str, card_id: str, actor_user_id: str, action: str, note: str = "") -> str:
    if action not in {"block", "unblock", "revoke"}:
        raise RFIDInvalid("Action must be block, unblock, or revoke")
    note = note.strip()[:255] if isinstance(note, str) else ""
    with Session(db.engine, expire_on_commit=False) as sql:
        card = sql.execute(select(RFIDCard).where(
            RFIDCard.school_id == school_id,
            RFIDCard.id == card_id,
        ).with_for_update()).scalar_one_or_none()
        if card is None:
            raise RFIDNotFound("RFID card not found")
        if card.status == "revoked":
            raise RFIDConflict("Revoked RFID cards cannot be reactivated")
        if action == "block" and card.status != "active":
            raise RFIDConflict("Only active cards can be blocked")
        if action == "unblock" and card.status != "blocked":
            raise RFIDConflict("Only blocked cards can be unblocked")
        if action == "revoke" and card.status not in {"active", "blocked"}:
            raise RFIDConflict("Card cannot be revoked from its current state")
        card.status = {"block": "blocked", "unblock": "active", "revoke": "revoked"}[action]
        if action == "unblock":
            card.failed_pin_attempts = 0
            card.locked_until = None
        sql.add(RFIDCardEvent(
            school_id=school_id, rfid_card_id=card.id,
            actor_user_id=actor_user_id, action=f"card_{action}", note=note,
        ))
        sql.commit()
        return card.status
