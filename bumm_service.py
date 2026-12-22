"""Tenant- and role-scoped BUMM provisioning, catalog, and settlement workflows."""
from __future__ import annotations

from datetime import datetime, timezone
import re
import uuid

from werkzeug.security import generate_password_hash
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database import (
    BusinessUnit, BusinessUnitMembership, InventoryMovement, JournalEntry,
    JournalLine, LedgerAccount, Organization, OrganizationMembership, Product,
    SaleRefund, SalesItem, SalesTransaction, School, SchoolMembership, SettlementRequest, Student, StudentAccount,
    User, Wallet, WalletLimitChange, WalletTransaction, db, integer_units,
)
from rbac import has_permission


class BUMMWorkflowError(Exception):
    pass

class BUMMNotFound(BUMMWorkflowError):
    pass

class BUMMForbidden(BUMMWorkflowError):
    pass

class BUMMConflict(BUMMWorkflowError):
    pass

class BUMMInvalid(BUMMWorkflowError):
    pass

class BUMMLedgerError(BUMMWorkflowError):
    pass


UNIT_MANAGER_ROLES = {"admin", "manager"}


def _reference(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16].upper()}"


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")[:80]
    if not slug:
        raise BUMMInvalid("Nama atau slug unit usaha tidak valid")
    return slug


def _active_unit_member(session, *, school_id, business_unit_id, user_id, roles):
    user = session.execute(select(User).where(User.id == user_id, User.status == "active")).scalar_one_or_none()
    membership = session.execute(select(BusinessUnitMembership).where(
        BusinessUnitMembership.school_id == school_id,
        BusinessUnitMembership.business_unit_id == business_unit_id,
        BusinessUnitMembership.user_id == user_id,
        BusinessUnitMembership.status == "active",
        BusinessUnitMembership.role.in_(roles),
    )).scalar_one_or_none()
    if user is None or membership is None:
        raise BUMMForbidden("Akun tidak memiliki izin untuk unit usaha ini")
    return membership


def create_relational_student(*, school_id: str, actor_user_id: str, student_number: str,
                              full_name: str, class_name: str, email: str, password: str,
                              daily_limit_minor=15000, weekly_limit_minor=85000,
                              per_transaction_limit_minor=15000):
    student_number = student_number.strip() if isinstance(student_number, str) else ""
    full_name = full_name.strip() if isinstance(full_name, str) else ""
    class_name = class_name.strip() if isinstance(class_name, str) else ""
    email = email.strip().lower() if isinstance(email, str) else ""
    if not 1 <= len(student_number) <= 64:
        raise BUMMInvalid("Nomor siswa wajib diisi (maksimal 64 karakter)")
    if not 1 <= len(full_name) <= 180:
        raise BUMMInvalid("Nama lengkap wajib diisi (maksimal 180 karakter)")
    if not class_name or len(class_name) > 80:
        raise BUMMInvalid("Kelas/rombel wajib diisi (maksimal 80 karakter)")
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise BUMMInvalid("Email login siswa tidak valid")
    if not isinstance(password, str) or len(password) < 12 or len(password) > 128:
        raise BUMMInvalid("Kata sandi awal harus terdiri dari 12–128 karakter")
    try:
        daily = integer_units(daily_limit_minor, minimum=0)
        weekly = integer_units(weekly_limit_minor, minimum=0)
        per_transaction = integer_units(per_transaction_limit_minor, minimum=0)
    except (TypeError, ValueError):
        raise BUMMInvalid("Limit dompet harus berupa bilangan bulat nonnegatif") from None
    if not has_permission(actor_user_id, school_id, "students.manage"):
        raise BUMMForbidden("Tidak memiliki izin menambahkan siswa di sekolah ini")
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        school = session.execute(select(School).where(School.id == school_id, School.status == "active")).scalar_one_or_none()
        actor = session.execute(select(User).where(User.id == actor_user_id, User.status == "active")).scalar_one_or_none()
        if school is None or actor is None:
            raise BUMMNotFound("Sekolah atau akun admin aktif tidak ditemukan")
        user = User(email=email, full_name=full_name, password_hash=generate_password_hash(password), status="active")
        session.add(user)
        session.flush()
        student = Student(school_id=school_id, student_number=student_number, full_name=full_name,
                          class_name=class_name, created_by_user_id=actor_user_id, status="active")
        session.add(student)
        session.flush()
        session.add_all([
            SchoolMembership(school_id=school_id, user_id=user.id, role_key="student", status="active"),
            StudentAccount(school_id=school_id, student_id=student.id, user_id=user.id, relationship="student", status="active"),
            Wallet(school_id=school_id, student_id=student.id, balance_minor=0, status="active",
                   daily_limit_minor=daily, weekly_limit_minor=weekly,
                   per_transaction_limit_minor=per_transaction),
        ])
        session.flush()
        return student, user


def create_business_unit(*, organization_id: str, school_id: str, name: str, category: str,
                         pos_mode: str, created_by: str, manager_email: str | None = None) -> BusinessUnit:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 180:
        raise BUMMInvalid("Nama unit usaha wajib diisi (maksimal 180 karakter)")
    category = category.strip().lower() if isinstance(category, str) else ""
    if not category or len(category) > 64:
        raise BUMMInvalid("Kategori unit usaha wajib diisi")
    if not isinstance(pos_mode, str) or pos_mode not in {"retail", "canteen"}:
        raise BUMMInvalid("Mode POS harus retail atau canteen")
    if not has_permission(created_by, school_id, "business_units.manage"):
        raise BUMMForbidden("Tidak memiliki izin mengelola unit usaha untuk sekolah ini")
    slug = _slug(name)
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        org = session.execute(select(Organization).where(Organization.id == organization_id, Organization.status == "active")).scalar_one_or_none()
        school = session.execute(select(School).where(School.id == school_id, School.status == "active")).scalar_one_or_none()
        creator = session.execute(select(User).where(User.id == created_by, User.status == "active")).scalar_one_or_none()
        if org is None or school is None or creator is None or school.organization_id != organization_id:
            raise BUMMNotFound("Yayasan atau sekolah aktif tidak ditemukan")
        manager = None
        if manager_email:
            manager = session.execute(select(User).where(User.email == manager_email.strip().lower(), User.status == "active")).scalar_one_or_none()
            if manager is None:
                raise BUMMNotFound("Email pengelola belum terdaftar sebagai pengguna aktif")
            school_member = session.execute(select(SchoolMembership.id).where(SchoolMembership.school_id == school_id, SchoolMembership.user_id == manager.id, SchoolMembership.status == "active")).first()
            org_member = session.execute(select(OrganizationMembership.id).where(OrganizationMembership.organization_id == organization_id, OrganizationMembership.user_id == manager.id, OrganizationMembership.status == "active")).first()
            if not school_member and not org_member:
                raise BUMMForbidden("Pengelola harus menjadi anggota yayasan atau sekolah terkait")
        unit = BusinessUnit(organization_id=organization_id, school_id=school_id, name=name.strip(), slug=slug, category=category, pos_mode=pos_mode, status="active")
        session.add(unit)
        session.flush()
        session.add(BusinessUnitMembership(school_id=school_id, business_unit_id=unit.id, user_id=created_by, role="admin", status="active"))
        if manager and manager.id != created_by:
            session.add(BusinessUnitMembership(school_id=school_id, business_unit_id=unit.id, user_id=manager.id, role="manager", status="active"))
        session.flush()
        return unit


def add_business_unit_member(*, school_id: str, business_unit_id: str, actor_user_id: str, email: str, role: str) -> BusinessUnitMembership:
    if role not in {"admin", "manager", "cashier", "inventory_staff"}:
        raise BUMMInvalid("Peran BUMM tidak valid")
    email = email.strip().lower() if isinstance(email, str) else ""
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        unit = session.execute(select(BusinessUnit).where(BusinessUnit.school_id == school_id, BusinessUnit.id == business_unit_id, BusinessUnit.status == "active")).scalar_one_or_none()
        if unit is None:
            raise BUMMNotFound("Unit usaha tidak ditemukan")
        actor = session.execute(select(User).where(User.id == actor_user_id, User.status == "active")).scalar_one_or_none()
        manager_membership = session.execute(select(BusinessUnitMembership.id).where(
            BusinessUnitMembership.school_id == school_id, BusinessUnitMembership.business_unit_id == business_unit_id,
            BusinessUnitMembership.user_id == actor_user_id, BusinessUnitMembership.status == "active",
            BusinessUnitMembership.role.in_(UNIT_MANAGER_ROLES),
        )).first()
        if actor is None or (not manager_membership and not has_permission(actor_user_id, school_id, "business_units.users.manage")):
            raise BUMMForbidden("Tidak memiliki izin mengelola anggota unit usaha ini")
        user = session.execute(select(User).where(User.email == email, User.status == "active")).scalar_one_or_none()
        if user is None:
            raise BUMMNotFound("Email belum terdaftar sebagai pengguna aktif")
        school_member = session.execute(select(SchoolMembership.id).where(SchoolMembership.school_id == school_id, SchoolMembership.user_id == user.id, SchoolMembership.status == "active")).first()
        org_member = session.execute(select(OrganizationMembership.id).where(OrganizationMembership.organization_id == unit.organization_id, OrganizationMembership.user_id == user.id, OrganizationMembership.status == "active")).first()
        if not school_member and not org_member:
            raise BUMMForbidden("Pengguna harus menjadi anggota yayasan atau sekolah unit usaha")
        existing = session.execute(select(BusinessUnitMembership).where(
            BusinessUnitMembership.school_id == school_id, BusinessUnitMembership.business_unit_id == business_unit_id,
            BusinessUnitMembership.user_id == user.id,
        )).scalar_one_or_none()
        if existing:
            if existing.status == "active":
                raise BUMMConflict("Pengguna sudah aktif pada unit usaha ini")
            existing.role, existing.status = role, "active"
            session.flush()
            return existing
        member = BusinessUnitMembership(school_id=school_id, business_unit_id=business_unit_id, user_id=user.id, role=role, status="active")
        session.add(member)
        session.flush()
        return member


def create_product(*, school_id: str, business_unit_id: str, actor_user_id: str,
                   sku: str, barcode: str | None, name: str, unit_price_minor: int,
                   stock_quantity: int = 0) -> Product:
    if not isinstance(sku, str) or not sku.strip() or len(sku.strip()) > 64:
        raise BUMMInvalid("SKU wajib diisi (maksimal 64 karakter)")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 180:
        raise BUMMInvalid("Nama produk wajib diisi")
    if barcode is not None:
        if not isinstance(barcode, str):
            raise BUMMInvalid("Barcode tidak valid")
        barcode = barcode.strip() or None
        if barcode and len(barcode) > 96:
            raise BUMMInvalid("Barcode terlalu panjang")
    try:
        unit_price_minor = integer_units(unit_price_minor, minimum=1)
        stock_quantity = integer_units(stock_quantity, minimum=0)
    except (TypeError, ValueError):
        raise BUMMInvalid("Harga harus bilangan bulat positif dan stok bilangan bulat nonnegatif") from None
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        unit = session.execute(select(BusinessUnit).where(BusinessUnit.school_id == school_id, BusinessUnit.id == business_unit_id, BusinessUnit.status == "active", BusinessUnit.pos_mode == "retail")).scalar_one_or_none()
        if unit is None:
            raise BUMMNotFound("Unit retail aktif tidak ditemukan")
        _active_unit_member(session, school_id=school_id, business_unit_id=business_unit_id, user_id=actor_user_id, roles={"admin", "manager", "inventory_staff"})
        product = Product(school_id=school_id, business_unit_id=business_unit_id, sku=sku.strip(), barcode=barcode, name=name.strip(), unit_price_minor=unit_price_minor, stock_quantity=stock_quantity, status="active")
        session.add(product)
        session.flush()
        if stock_quantity:
            session.add(InventoryMovement(school_id=school_id, business_unit_id=business_unit_id, product_id=product.id, quantity_delta=stock_quantity, reason="restock", actor_user_id=actor_user_id))
        session.flush()
        return product


def restock_product(*, school_id: str, business_unit_id: str, product_id: str, actor_user_id: str, quantity: int) -> Product:
    try:
        quantity = integer_units(quantity, minimum=1)
    except (TypeError, ValueError):
        raise BUMMInvalid("Jumlah stok harus bilangan bulat positif") from None
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        _active_unit_member(session, school_id=school_id, business_unit_id=business_unit_id, user_id=actor_user_id, roles={"admin", "manager", "inventory_staff"})
        product = session.execute(select(Product).where(Product.school_id == school_id, Product.business_unit_id == business_unit_id, Product.id == product_id, Product.status == "active").with_for_update()).scalar_one_or_none()
        if product is None:
            raise BUMMNotFound("Produk aktif tidak ditemukan")
        product.stock_quantity += quantity
        session.add(InventoryMovement(school_id=school_id, business_unit_id=business_unit_id, product_id=product.id, quantity_delta=quantity, reason="restock", actor_user_id=actor_user_id))
        session.flush()
        return product


def available_settlement_minor(*, school_id: str, business_unit_id: str, session=None) -> int:
    owns_session = session is None
    session = session or Session(db.engine, expire_on_commit=False)
    try:
        sales = int(session.execute(select(func.coalesce(func.sum(SalesTransaction.amount_minor), 0)).where(
            SalesTransaction.school_id == school_id, SalesTransaction.business_unit_id == business_unit_id,
            SalesTransaction.status == "posted",
        )).scalar_one())
        reserved = int(session.execute(select(func.coalesce(func.sum(SettlementRequest.amount_minor), 0)).where(
            SettlementRequest.school_id == school_id, SettlementRequest.business_unit_id == business_unit_id,
            SettlementRequest.status.in_(["approved", "paid"]),
        )).scalar_one())
        refunded = int(session.execute(select(func.coalesce(func.sum(SaleRefund.amount_minor), 0)).where(
            SaleRefund.school_id == school_id, SaleRefund.business_unit_id == business_unit_id,
        )).scalar_one())
        return max(0, sales - reserved - refunded)
    finally:
        if owns_session:
            session.close()


def submit_settlement(*, school_id: str, business_unit_id: str, actor_user_id: str,
                      amount_minor: int, idempotency_key: str) -> SettlementRequest:
    if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 120:
        raise BUMMInvalid("Kunci idempotensi wajib diisi")
    try:
        amount_minor = integer_units(amount_minor, minimum=1)
    except (TypeError, ValueError):
        raise BUMMInvalid("Jumlah settlement harus bilangan bulat positif") from None
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        unit = session.execute(select(BusinessUnit).where(BusinessUnit.school_id == school_id, BusinessUnit.id == business_unit_id, BusinessUnit.status == "active").with_for_update()).scalar_one_or_none()
        if unit is None:
            raise BUMMNotFound("Unit usaha aktif tidak ditemukan")
        _active_unit_member(session, school_id=school_id, business_unit_id=business_unit_id, user_id=actor_user_id, roles=UNIT_MANAGER_ROLES)
        duplicate = session.execute(select(SettlementRequest).where(SettlementRequest.school_id == school_id, SettlementRequest.business_unit_id == business_unit_id, SettlementRequest.idempotency_key == idempotency_key)).scalar_one_or_none()
        if duplicate:
            if duplicate.amount_minor != amount_minor:
                raise BUMMConflict("Kunci settlement sudah dipakai untuk jumlah berbeda")
            return duplicate
        if amount_minor > available_settlement_minor(school_id=school_id, business_unit_id=business_unit_id, session=session):
            raise BUMMConflict("Jumlah melebihi saldo merchant yang tersedia")
        record = SettlementRequest(school_id=school_id, business_unit_id=business_unit_id, reference=_reference("SET"), idempotency_key=idempotency_key, amount_minor=amount_minor, status="submitted", requested_by=actor_user_id)
        session.add(record)
        session.flush()
        return record


def resolve_settlement(*, organization_id: str, school_id: str, request_id: str,
                       actor_user_id: str, approve: bool, note: str = "") -> SettlementRequest:
    if not has_permission(actor_user_id, school_id, "business_units.settlement.approve"):
        raise BUMMForbidden("Tidak memiliki izin meninjau settlement")
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        record = session.execute(select(SettlementRequest).where(SettlementRequest.school_id == school_id, SettlementRequest.id == request_id).with_for_update()).scalar_one_or_none()
        if record is None:
            raise BUMMNotFound("Permintaan settlement tidak ditemukan")
        unit = session.execute(select(BusinessUnit).where(BusinessUnit.organization_id == organization_id, BusinessUnit.school_id == school_id, BusinessUnit.id == record.business_unit_id).with_for_update()).scalar_one_or_none()
        if unit is None:
            raise BUMMNotFound("Unit usaha tidak ditemukan pada yayasan ini")
        if record.status != "submitted":
            raise BUMMConflict("Permintaan settlement sudah ditinjau")
        if approve and record.amount_minor > available_settlement_minor(school_id=school_id, business_unit_id=unit.id, session=session):
            raise BUMMConflict("Saldo merchant tidak lagi mencukupi untuk menyetujui permintaan")
        record.status = "approved" if approve else "rejected"
        record.reviewed_by = actor_user_id
        record.reviewed_at = datetime.now(timezone.utc)
        record.decision_note = (note or "").strip()[:255]
        session.flush()
        return record


def mark_settlement_paid(*, organization_id: str, school_id: str, request_id: str,
                         actor_user_id: str, payment_reference: str) -> SettlementRequest:
    payment_reference = payment_reference.strip() if isinstance(payment_reference, str) else ""
    if not payment_reference or len(payment_reference) > 120:
        raise BUMMInvalid("Referensi pembayaran wajib diisi dan maksimal 120 karakter")
    if not has_permission(actor_user_id, school_id, "business_units.settlement.pay"):
        raise BUMMForbidden("Tidak memiliki izin mencatat pembayaran settlement")
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        record = session.execute(select(SettlementRequest).where(SettlementRequest.school_id == school_id, SettlementRequest.id == request_id).with_for_update()).scalar_one_or_none()
        if record is None:
            raise BUMMNotFound("Permintaan settlement tidak ditemukan")
        unit = session.execute(select(BusinessUnit).where(BusinessUnit.organization_id == organization_id, BusinessUnit.school_id == school_id, BusinessUnit.id == record.business_unit_id).with_for_update()).scalar_one_or_none()
        if unit is None:
            raise BUMMNotFound("Unit usaha tidak ditemukan pada yayasan ini")
        if record.status != "approved":
            raise BUMMConflict("Hanya settlement yang disetujui dapat dicatat lunas")
        accounts = {row.code: row for row in session.execute(select(LedgerAccount).where(LedgerAccount.school_id == school_id, LedgerAccount.code.in_(["1000", "2300"]))).scalars()}
        if "1000" not in accounts or "2300" not in accounts:
            raise BUMMLedgerError("Akun kas dan utang merchant belum dikonfigurasi")
        now = datetime.now(timezone.utc)
        journal = JournalEntry(school_id=school_id, reference=_reference("PAY"), status="draft", description=f"Pembayaran settlement {record.reference} - {unit.name}", created_by=actor_user_id, posted_at=now)
        session.add(journal)
        session.flush()
        session.add_all([
            JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=accounts["2300"].id, debit_minor=record.amount_minor, credit_minor=0, memo="Pelunasan utang settlement merchant"),
            JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=accounts["1000"].id, debit_minor=0, credit_minor=record.amount_minor, memo=f"Transfer {payment_reference}"),
        ])
        record.status = "paid"
        record.journal_entry_id = journal.id
        record.payment_reference = payment_reference
        record.paid_by = actor_user_id
        record.paid_at = now
        journal.status = "posted"
        session.flush()
        return record


def get_wallet_limits(*, school_id: str, student_number: str, actor_user_id: str):
    if not isinstance(student_number, str) or not student_number.strip() or len(student_number.strip()) > 64:
        raise BUMMInvalid("Nomor siswa wajib diisi dan maksimal 64 karakter")
    if not has_permission(actor_user_id, school_id, "wallet.limits.manage"):
        raise BUMMForbidden("Tidak memiliki izin mengelola limit dompet")
    with Session(db.engine, expire_on_commit=False) as session:
        row = session.execute(select(Student, Wallet).join(Wallet, (Wallet.school_id == Student.school_id) & (Wallet.student_id == Student.id)).where(
            Student.school_id == school_id, Student.student_number == student_number.strip(), Student.status == "active",
        )).first()
        if row is None:
            raise BUMMNotFound("Siswa aktif atau dompetnya tidak ditemukan")
        student, wallet = row
        history = session.execute(select(WalletLimitChange).where(WalletLimitChange.school_id == school_id, WalletLimitChange.wallet_id == wallet.id).order_by(WalletLimitChange.created_at.desc()).limit(20)).scalars().all()
        return {
            "student_id": student.id, "student_number": student.student_number, "student_name": student.full_name,
            "daily_limit_minor": wallet.daily_limit_minor, "weekly_limit_minor": wallet.weekly_limit_minor,
            "per_transaction_limit_minor": wallet.per_transaction_limit_minor,
            "history": [{"created_at": h.created_at.isoformat() if h.created_at else None, "actor_user_id": h.actor_user_id,
                "previous": {"daily_limit_minor": h.previous_daily_limit_minor, "weekly_limit_minor": h.previous_weekly_limit_minor, "per_transaction_limit_minor": h.previous_per_transaction_limit_minor},
                "new": {"daily_limit_minor": h.new_daily_limit_minor, "weekly_limit_minor": h.new_weekly_limit_minor, "per_transaction_limit_minor": h.new_per_transaction_limit_minor}} for h in history],
        }


def update_wallet_limits(*, school_id: str, student_number: str, actor_user_id: str,
                         daily_limit_minor, weekly_limit_minor, per_transaction_limit_minor):
    if not isinstance(student_number, str) or not student_number.strip() or len(student_number.strip()) > 64:
        raise BUMMInvalid("Nomor siswa wajib diisi dan maksimal 64 karakter")
    if not has_permission(actor_user_id, school_id, "wallet.limits.manage"):
        raise BUMMForbidden("Tidak memiliki izin mengelola limit dompet")
    try:
        new_daily = integer_units(daily_limit_minor, minimum=0)
        new_weekly = integer_units(weekly_limit_minor, minimum=0)
        new_per_tx = integer_units(per_transaction_limit_minor, minimum=0)
    except (TypeError, ValueError):
        raise BUMMInvalid("Limit harus berupa bilangan bulat nonnegatif; nol berarti tanpa batas") from None
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        row = session.execute(select(Student, Wallet).join(Wallet, (Wallet.school_id == Student.school_id) & (Wallet.student_id == Student.id)).where(
            Student.school_id == school_id, Student.student_number == student_number.strip(), Student.status == "active",
        ).with_for_update()).first()
        if row is None:
            raise BUMMNotFound("Siswa aktif atau dompetnya tidak ditemukan")
        student, wallet = row
        previous = (wallet.daily_limit_minor, wallet.weekly_limit_minor, wallet.per_transaction_limit_minor)
        wallet.daily_limit_minor, wallet.weekly_limit_minor, wallet.per_transaction_limit_minor = new_daily, new_weekly, new_per_tx
        if previous != (new_daily, new_weekly, new_per_tx):
            session.add(WalletLimitChange(
                school_id=school_id, wallet_id=wallet.id, student_id=student.id, actor_user_id=actor_user_id,
                previous_daily_limit_minor=previous[0], new_daily_limit_minor=new_daily,
                previous_weekly_limit_minor=previous[1], new_weekly_limit_minor=new_weekly,
                previous_per_transaction_limit_minor=previous[2], new_per_transaction_limit_minor=new_per_tx,
            ))
        session.flush()
        return {"student_number": student.student_number, "student_name": student.full_name,
            "daily_limit_minor": wallet.daily_limit_minor, "weekly_limit_minor": wallet.weekly_limit_minor,
            "per_transaction_limit_minor": wallet.per_transaction_limit_minor}


def refund_sale(*, school_id: str, business_unit_id: str, sale_id: str,
                actor_user_id: str, idempotency_key: str, reason: str) -> SaleRefund:
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 100:
        raise BUMMInvalid("Kunci idempotensi refund wajib diisi (maksimal 100 karakter)")
    reason = reason.strip() if isinstance(reason, str) else ""
    if len(reason) < 4 or len(reason) > 255:
        raise BUMMInvalid("Alasan refund wajib diisi (4–255 karakter)")
    if not has_permission(actor_user_id, school_id, "pos.refund.process"):
        raise BUMMForbidden("Tidak memiliki izin memproses refund")
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        unit = session.execute(select(BusinessUnit).where(
            BusinessUnit.school_id == school_id, BusinessUnit.id == business_unit_id,
        ).with_for_update()).scalar_one_or_none()
        if unit is None:
            raise BUMMNotFound("Unit usaha tidak ditemukan")
        sale = session.execute(select(SalesTransaction).where(
            SalesTransaction.school_id == school_id,
            SalesTransaction.business_unit_id == business_unit_id,
            SalesTransaction.id == sale_id,
        ).with_for_update()).scalar_one_or_none()
        if sale is None:
            raise BUMMNotFound("Transaksi penjualan tidak ditemukan")
        duplicate = session.execute(select(SaleRefund).where(
            SaleRefund.school_id == school_id, SaleRefund.idempotency_key == idempotency_key,
        )).scalar_one_or_none()
        if duplicate:
            if duplicate.sales_transaction_id != sale_id or duplicate.business_unit_id != business_unit_id:
                raise BUMMConflict("Kunci idempotensi refund digunakan untuk penjualan lain")
            return duplicate
        prior_refund = session.execute(select(SaleRefund).where(
            SaleRefund.school_id == school_id,
            SaleRefund.business_unit_id == business_unit_id,
            SaleRefund.sales_transaction_id == sale_id,
        )).scalar_one_or_none()
        if prior_refund:
            raise BUMMConflict("Penjualan ini sudah direfund")
        if sale.status != "posted":
            raise BUMMConflict("Hanya transaksi posted yang dapat direfund")
        available = available_settlement_minor(school_id=school_id, business_unit_id=business_unit_id, session=session)
        if sale.amount_minor > available:
            raise BUMMConflict("Refund ditahan: saldo merchant yang belum disettlement tidak mencukupi")
        wallet = session.execute(select(Wallet).where(
            Wallet.school_id == school_id, Wallet.id == sale.wallet_id,
        ).with_for_update()).scalar_one_or_none()
        if wallet is None or wallet.status == "closed":
            raise BUMMConflict("Dompet siswa tidak tersedia untuk menerima refund")
        max_amount = 9_223_372_036_854_775_807
        if wallet.balance_minor + sale.amount_minor > max_amount:
            raise BUMMConflict("Saldo refund melebihi batas penyimpanan")
        accounts = {row.code: row for row in session.execute(select(LedgerAccount).where(
            LedgerAccount.school_id == school_id, LedgerAccount.code.in_(["2100", "2300"]),
        )).scalars()}
        if "2100" not in accounts or "2300" not in accounts:
            raise BUMMLedgerError("Akun liabilitas dompet dan merchant belum dikonfigurasi")
        items = session.execute(select(SalesItem).where(
            SalesItem.school_id == school_id,
            SalesItem.business_unit_id == business_unit_id,
            SalesItem.sales_transaction_id == sale_id,
        )).scalars().all()
        if sale.pos_mode == "retail" and not items:
            raise BUMMConflict("Snapshot item retail tidak lengkap; refund ditahan untuk pemeriksaan manual")
        products = {}
        for item in items:
            product = session.execute(select(Product).where(
                Product.school_id == school_id,
                Product.business_unit_id == business_unit_id,
                Product.id == item.product_id,
            ).with_for_update()).scalar_one_or_none()
            if product is None:
                raise BUMMConflict("Produk penjualan tidak ditemukan; refund ditahan untuk pemeriksaan manual")
            if product.stock_quantity + item.quantity > max_amount:
                raise BUMMConflict("Stok hasil retur melebihi batas penyimpanan")
            products[product.id] = (product, item.quantity)
        now = datetime.now(timezone.utc)
        reference = _reference("REF")
        journal = JournalEntry(
            school_id=school_id, reference=reference, status="draft",
            description=f"Refund POS {sale.reference} - {reason[:180]}",
            created_by=actor_user_id, posted_at=now,
        )
        session.add(journal)
        session.flush()
        wallet_tx = WalletTransaction(
            school_id=school_id, wallet_id=wallet.id, journal_entry_id=journal.id,
            reference=reference, idempotency_key=f"pos-refund:{idempotency_key}",
            kind="refund", amount_minor=sale.amount_minor,
            balance_before_minor=wallet.balance_minor,
            balance_after_minor=wallet.balance_minor + sale.amount_minor,
            status="posted", source="pos_refund", actor_user_id=actor_user_id,
        )
        session.add(wallet_tx)
        session.flush()
        session.add_all([
            JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=accounts["2300"].id, debit_minor=sale.amount_minor, credit_minor=0, memo="Pembatalan utang penjualan merchant"),
            JournalLine(school_id=school_id, journal_entry_id=journal.id, account_id=accounts["2100"].id, debit_minor=0, credit_minor=sale.amount_minor, memo="Pengembalian liabilitas saldo siswa"),
        ])
        wallet.balance_minor += sale.amount_minor
        for product, quantity in products.values():
            product.stock_quantity += quantity
            session.add(InventoryMovement(
                school_id=school_id, business_unit_id=business_unit_id,
                product_id=product.id, sales_transaction_id=sale.id,
                quantity_delta=quantity, reason="return", actor_user_id=actor_user_id,
            ))
        refund = SaleRefund(
            school_id=school_id, business_unit_id=business_unit_id,
            sales_transaction_id=sale.id, wallet_transaction_id=wallet_tx.id,
            journal_entry_id=journal.id, reference=reference,
            idempotency_key=idempotency_key, amount_minor=sale.amount_minor,
            reason=reason, processed_by=actor_user_id,
        )
        session.add(refund)
        journal.status = "posted"
        session.flush()
        return refund
