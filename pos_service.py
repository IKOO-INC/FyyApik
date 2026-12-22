"""Tenant-scoped POS authorization and student wallet purchase workflow.

This service deliberately exposes simulator-driven payment only. It records an
attempt for each known merchant/student checkout; only successful purchases
create wallet transactions, posted journal entries, sales, and stock movements.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import hashlib
import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import (
    BusinessUnit,
    BusinessUnitMembership,
    InventoryMovement,
    JournalEntry,
    JournalLine,
    LedgerAccount,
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
    RFIDCard,
    db,
    integer_units,
    utcnow,
)


class POSWorkflowError(Exception):
    """Expected POS business-rule failure."""


class POSNotFound(POSWorkflowError):
    pass


class POSForbidden(POSWorkflowError):
    pass

class POSConflict(POSWorkflowError):
    pass

class POSInvalidRequest(POSWorkflowError):
    pass


ALLOWED_POS_ROLES = {"admin", "manager", "cashier"}
MAX_INTEGER_CURRENCY_UNITS = 9_223_372_036_854_775_807


def _day_start(school: School, now: datetime) -> datetime:
    try:
        zone = ZoneInfo(school.timezone)
    except ZoneInfoNotFoundError:
        zone = timezone.utc
    local = now.astimezone(zone)
    return datetime.combine(local.date(), time.min, tzinfo=zone).astimezone(timezone.utc)


def _week_start(school: School, now: datetime) -> datetime:
    try:
        zone = ZoneInfo(school.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        zone = timezone.utc
    local = now.astimezone(zone)
    monday = local.date() - timedelta(days=local.weekday())
    return datetime.combine(monday, time.min, tzinfo=zone).astimezone(timezone.utc)


def _safe_mode_amount(unit: BusinessUnit, amount_minor, items):
    if unit.pos_mode == "canteen":
        if items not in (None, [], ()):
            raise POSInvalidRequest("Regular canteen mode accepts one manually entered amount")
        try:
            amount = integer_units(amount_minor, minimum=1)
        except ValueError as exc:
            raise POSInvalidRequest("Purchase amount must be a positive integer currency amount") from exc
        if amount > MAX_INTEGER_CURRENCY_UNITS:
            raise POSInvalidRequest("Purchase amount exceeds the supported currency range")
        return amount, []
    if amount_minor is not None:
        raise POSInvalidRequest("Retail total is calculated from server-side product prices")
    if not isinstance(items, list) or not items or len(items) > 100:
        raise POSInvalidRequest("Retail cart must contain between 1 and 100 product lines")
    normalized = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("product_id"), str):
            raise POSInvalidRequest("Each retail line requires a product identifier")
        try:
            quantity = integer_units(item.get("quantity"), minimum=1)
        except ValueError as exc:
            raise POSInvalidRequest("Product quantity must be a positive integer") from exc
        if quantity > MAX_INTEGER_CURRENCY_UNITS:
            raise POSInvalidRequest("Product quantity exceeds the supported range")
        normalized.append((item["product_id"], quantity))
    if len({product_id for product_id, _quantity in normalized}) != len(normalized):
        raise POSInvalidRequest("Combine duplicate products into one cart line")
    return 0, normalized


def create_purchase(
    *, school_id: str,
    business_unit_id: str,
    student_id: str,
    cashier_user_id: str,
    idempotency_key: str,
    amount_minor=None,
    items=None,
    device_reference: str | None = None,
    rfid_card_id: str | None = None,
) -> PurchaseAttempt:
    """Authorize one purchase and atomically post its financial/inventory effects.

    ``amount_minor`` is accepted only for a canteen unit. Retail prices and stock
    are read from the database and totals are recalculated server-side. Zero
    spending-limit values mean no limit. Rejected attempts commit only an audit
    row; they never mutate wallet balances, stock, sales totals, or the GL.
    """
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 120:
        raise POSInvalidRequest("A valid idempotency key is required")
    if not isinstance(student_id, str) or not student_id:
        raise POSInvalidRequest("Student identity is required")
    if device_reference is not None and (not isinstance(device_reference, str) or len(device_reference) > 120):
        raise POSInvalidRequest("Invalid device reference")

    try:
        with Session(db.engine, expire_on_commit=False) as sql, sql.begin():
            unit = sql.execute(select(BusinessUnit).where(
                BusinessUnit.school_id == school_id,
                BusinessUnit.id == business_unit_id,
            ).with_for_update()).scalar_one_or_none()
            school = sql.execute(select(School).where(School.id == school_id)).scalar_one_or_none()
            user = sql.execute(select(User).where(User.id == cashier_user_id, User.status == "active")).scalar_one_or_none()
            membership = sql.execute(select(BusinessUnitMembership).where(
                BusinessUnitMembership.school_id == school_id,
                BusinessUnitMembership.business_unit_id == business_unit_id,
                BusinessUnitMembership.user_id == cashier_user_id,
                BusinessUnitMembership.status == "active",
                BusinessUnitMembership.role.in_(ALLOWED_POS_ROLES),
            )).scalar_one_or_none()
            if unit is None or school is None or school.status != "active":
                raise POSNotFound("Business unit not found in the selected institution")
            organization = sql.get(Organization, unit.organization_id)
            if organization is None or organization.status != "active" or school.organization_id != unit.organization_id:
                raise POSNotFound("Business unit is not active for this institution")
            if user is None or membership is None:
                raise POSForbidden("Cashier is not authorized for this business unit")

            amount, normalized_items = _safe_mode_amount(unit, amount_minor, items)
            request_payload = {
                "mode": unit.pos_mode,
                "student_id": student_id,
                "cashier_user_id": cashier_user_id,
                "rfid_card_id": rfid_card_id,
                "amount_minor": amount if unit.pos_mode == "canteen" else None,
                "items": sorted(normalized_items) if unit.pos_mode == "retail" else None,
            }
            request_fingerprint = hashlib.sha256(
                json.dumps(request_payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
            ).hexdigest()
            prior = sql.execute(select(PurchaseAttempt).where(
                PurchaseAttempt.school_id == school_id,
                PurchaseAttempt.business_unit_id == business_unit_id,
                PurchaseAttempt.idempotency_key == idempotency_key,
            )).scalar_one_or_none()
            if prior is not None:
                if prior.request_fingerprint != request_fingerprint:
                    raise POSConflict("Idempotency key was already used for a different purchase")
                return prior

            student = sql.execute(select(Student).where(
                Student.school_id == school_id,
                Student.id == student_id,
                Student.status == "active",
            )).scalar_one_or_none()
            if student is None:
                raise POSNotFound("Active student not found in this institution")
            if rfid_card_id is not None:
                card = sql.execute(select(RFIDCard).where(
                    RFIDCard.school_id == school_id,
                    RFIDCard.id == rfid_card_id,
                    RFIDCard.student_id == student_id,
                    RFIDCard.status == "active",
                ).with_for_update()).scalar_one_or_none()
                if card is None:
                    raise POSForbidden("RFID credential is no longer active for this student")
            wallet = sql.execute(select(Wallet).where(
                Wallet.school_id == school_id,
                Wallet.student_id == student_id,
            ).with_for_update()).scalar_one_or_none()
            if wallet is None:
                raise POSNotFound("Student wallet not found in this institution")

            product_rows: list[tuple[Product, int]] = []
            if unit.pos_mode == "retail":
                amount = 0
                for product_id, quantity in normalized_items:
                    product = sql.execute(select(Product).where(
                        Product.school_id == school_id,
                        Product.business_unit_id == business_unit_id,
                        Product.id == product_id,
                    ).with_for_update()).scalar_one_or_none()
                    if product is None or product.status != "active":
                        reason = "product_unavailable"
                        product_rows = []
                        break
                    product_rows.append((product, quantity))
                    amount += product.unit_price_minor * quantity
                else:
                    reason = None
                if product_rows and any(product.stock_quantity < quantity for product, quantity in product_rows):
                    reason = "insufficient_stock"
                elif product_rows and amount <= 0:
                    reason = "other"
                elif product_rows:
                    reason = None
            else:
                reason = None
            if amount > MAX_INTEGER_CURRENCY_UNITS:
                raise POSInvalidRequest("Retail total exceeds the supported currency range")

            now = utcnow()
            today_start = _day_start(school, now)
            spent_today = sql.execute(select(func.coalesce(func.sum(WalletTransaction.amount_minor), 0)).where(
                WalletTransaction.school_id == school_id,
                WalletTransaction.wallet_id == wallet.id,
                WalletTransaction.kind == "purchase",
                WalletTransaction.status == "posted",
                WalletTransaction.created_at >= today_start,
            )).scalar_one()
            daily_remaining = max(0, wallet.daily_limit_minor - int(spent_today)) if wallet.daily_limit_minor else None
            spent_week = sql.execute(select(func.coalesce(func.sum(WalletTransaction.amount_minor), 0)).where(
                WalletTransaction.school_id == school_id,
                WalletTransaction.wallet_id == wallet.id,
                WalletTransaction.kind == "purchase",
                WalletTransaction.status == "posted",
                WalletTransaction.created_at >= _week_start(school, now),
            )).scalar_one()
            weekly_remaining = max(0, wallet.weekly_limit_minor - int(spent_week)) if wallet.weekly_limit_minor else None
            if unit.status != "active":
                reason = "invalid_merchant"
            elif wallet.status == "frozen":
                reason = "wallet_frozen"
            elif wallet.status in {"blocked", "suspended", "closed"}:
                reason = "wallet_blocked"
            elif reason is None and wallet.per_transaction_limit_minor and amount > wallet.per_transaction_limit_minor:
                reason = "transaction_limit_exceeded"
            elif reason is None and wallet.daily_limit_minor and amount > daily_remaining:
                reason = "daily_limit_exceeded"
            elif reason is None and wallet.weekly_limit_minor and amount > weekly_remaining:
                reason = "weekly_limit_exceeded"
            elif reason is None and amount > wallet.balance_minor:
                reason = "insufficient_balance"

            attempt = PurchaseAttempt(
                school_id=school_id,
                business_unit_id=business_unit_id,
                wallet_id=wallet.id,
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
                pos_mode=unit.pos_mode,
                amount_minor=amount,
                status="rejected" if reason else "authorized",
                rejection_reason=reason,
                wallet_balance_minor=wallet.balance_minor,
                daily_remaining_minor=daily_remaining,
                weekly_remaining_minor=weekly_remaining,
                cashier_user_id=cashier_user_id,
                rfid_card_id=rfid_card_id,
                device_reference=device_reference,
            )
            if reason:
                sql.add(attempt)
                sql.flush()
                return attempt

            accounts = {row.code: row for row in sql.execute(select(LedgerAccount).where(
                LedgerAccount.school_id == school_id,
                LedgerAccount.code.in_(["2100", "2300"]),
            )).scalars()}
            if "2100" not in accounts or "2300" not in accounts:
                raise POSConflict("School wallet and merchant liability ledger accounts are not configured")
            before = wallet.balance_minor
            after = before - amount
            reference = "SALE-" + uuid.uuid4().hex[:16].upper()
            journal = JournalEntry(
                school_id=school_id,
                reference=reference,
                status="draft",
                description=f"POS purchase at {unit.name}",
                created_by=cashier_user_id,
                posted_at=now,
            )
            sql.add(journal)
            sql.flush()
            wallet_transaction = WalletTransaction(
                school_id=school_id,
                wallet_id=wallet.id,
                journal_entry_id=journal.id,
                reference=reference,
                idempotency_key=f"pos:{business_unit_id}:{idempotency_key}"[:120],
                kind="purchase",
                amount_minor=amount,
                balance_before_minor=before,
                balance_after_minor=after,
                status="posted",
                source="pos_simulator",
                actor_user_id=cashier_user_id,
            )
            sql.add(wallet_transaction)
            sql.flush()
            sale = SalesTransaction(
                school_id=school_id,
                business_unit_id=business_unit_id,
                wallet_id=wallet.id,
                wallet_transaction_id=wallet_transaction.id,
                reference=reference,
                idempotency_key=idempotency_key,
                pos_mode=unit.pos_mode,
                amount_minor=amount,
                cashier_user_id=cashier_user_id,
                rfid_card_id=rfid_card_id,
                status="posted",
            )
            sql.add(sale)
            sql.flush()
            sql.add_all([
                JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=accounts["2100"].id, debit_minor=amount, credit_minor=0, memo="Pengurangan liabilitas saldo siswa"),
                JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=accounts["2300"].id, debit_minor=0, credit_minor=amount, memo="Utang penjualan kepada merchant"),
            ])
            for product, quantity in product_rows:
                product.stock_quantity -= quantity
                sql.add(SalesItem(
                    school_id=school_id,
                    business_unit_id=business_unit_id,
                    sales_transaction_id=sale.id,
                    product_id=product.id,
                    quantity=quantity,
                    unit_price_minor=product.unit_price_minor,
                    subtotal_minor=product.unit_price_minor * quantity,
                ))
                sql.add(InventoryMovement(
                    school_id=school_id,
                    business_unit_id=business_unit_id,
                    product_id=product.id,
                    sales_transaction_id=sale.id,
                    quantity_delta=-quantity,
                    reason="sale",
                    actor_user_id=cashier_user_id,
                ))
            wallet.balance_minor = after
            journal.status = "posted"
            attempt.sales_transaction_id = sale.id
            sql.add(attempt)
            sql.flush()
            return attempt
    except IntegrityError:
        # Concurrent duplicate submissions may race on the idempotency unique
        # key. Return the committed first result rather than attempting a debit.
        with Session(db.engine, expire_on_commit=False) as sql:
            existing = sql.execute(select(PurchaseAttempt).where(
                PurchaseAttempt.school_id == school_id,
                PurchaseAttempt.business_unit_id == business_unit_id,
                PurchaseAttempt.idempotency_key == idempotency_key,
            )).scalar_one_or_none()
            if existing is not None:
                return existing
        raise POSConflict("Purchase could not be posted because of a concurrent request")
