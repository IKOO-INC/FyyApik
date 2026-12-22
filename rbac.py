"""Tenant-aware access control primitives for the relational data layer.

Controllers must call these helpers on every tenant-scoped request. An active
school selected in a cookie or submitted by the browser is never trusted until
membership is revalidated against the database.
"""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from database import (
    MembershipPermission,
    Organization,
    OrganizationMembership,
    PlatformRoleAssignment,
    Permission,
    Role,
    RolePermission,
    School,
    SchoolMembership,
    User,
    db,
)


class TenantAccessError(Exception):
    pass


class TenantSelectionRequired(TenantAccessError):
    """The user has more than one school and no validated school was selected."""


class UnauthorizedTenant(TenantAccessError):
    pass


# Deliberately small initial permission catalogue. Modules add permissions as
# their workflows are implemented; unknown permissions are always denied.
PERMISSION_CATALOG = {
    "school.settings.manage": "Change institution configuration",
    "students.read": "View student records",
    "students.manage": "Create and update student records",
    "academics.read": "View academic records",
    "academics.manage": "Manage academic records",
    "attendance.record": "Record attendance",
    "attendance.approve": "Approve attendance corrections",
    "grades.manage": "Enter and publish grades",
    "finance.read": "View school financial data",
    "finance.billing.manage": "Manage student invoices",
    "finance.payment.record": "Record verified student payments",
    "finance.payment.approve": "Approve financial payments",
    "finance.journal.post": "Post accounting journal entries",
    "wallet.read": "View authorized student wallets",
    "wallet.topup.request": "Submit a wallet top-up request",
    "wallet.topup.approve": "Verify a wallet top-up request",
    "wallet.limits.manage": "Configure student wallet spending limits",
    "wallet.sale.create": "Create a canteen wallet sale",
    "business_units.read": "View authorized business units and merchant activity",
    "business_units.manage": "Manage authorized foundation business units",
    "products.read": "View authorized business unit products",
    "products.manage": "Manage products and stock in an authorized business unit",
    "pos.purchase.create": "Process a student-wallet purchase at an authorized POS",
    "pos.refund.process": "Process a full refund to a student wallet",
    "pos.rejections.read": "Review rejected purchase attempts for authorized business units",
    "business_units.settlement.approve": "Approve or reject merchant settlement requests",
    "business_units.settlement.pay": "Record verified settlement payments to merchants",
    "business_units.users.manage": "Manage users assigned to authorized business units",
    "organization.schools.manage": "Manage schools in an authorized organization",
    "organization.finance.read": "View authorized organization financial summaries",
    "platform.tenants.manage": "Manage school and organization tenants globally",
}

ROLE_GRANTS = {
    "school_owner": set(PERMISSION_CATALOG) - {"organization.schools.manage", "organization.finance.read", "platform.tenants.manage"},
    "school_admin": {
        "school.settings.manage", "students.read", "students.manage",
        "academics.read", "academics.manage", "attendance.record",
        "attendance.approve", "grades.manage", "finance.read",
        "finance.billing.manage", "finance.payment.record",
        "finance.payment.approve", "finance.journal.post", "wallet.read",
        "wallet.topup.approve", "wallet.limits.manage", "business_units.read", "business_units.manage",
        "business_units.users.manage", "products.read", "products.manage", "pos.refund.process", "pos.rejections.read",
    },
    "academic_admin": {
        "students.read", "academics.read", "academics.manage",
        "attendance.record", "attendance.approve", "grades.manage",
    },
    "finance_admin": {
        "students.read", "finance.read", "finance.billing.manage",
        "finance.payment.record", "finance.payment.approve",
        "finance.journal.post", "wallet.read", "wallet.topup.approve", "wallet.limits.manage", "pos.refund.process",
    },
    "finance_approver": {
        "finance.read", "finance.payment.approve", "wallet.read",
        "wallet.topup.approve",
    },
    "treasurer": {
        "finance.read", "finance.payment.record", "finance.payment.approve",
        "finance.journal.post", "wallet.read", "wallet.topup.approve", "pos.refund.process",
    },
    "teacher": {"students.read", "academics.read", "attendance.record", "grades.manage"},
    "cashier": {"students.read", "finance.payment.record", "wallet.read", "wallet.sale.create", "pos.purchase.create"},
    "parent": {"academics.read", "wallet.read", "wallet.topup.request"},
    "student": {"academics.read", "wallet.read", "wallet.topup.request"},
    "foundation_owner": {"organization.finance.read", "organization.schools.manage", "business_units.read", "business_units.manage", "business_units.users.manage", "business_units.settlement.approve", "business_units.settlement.pay", "pos.rejections.read", "finance.read", "students.read"},
    "foundation_admin": {"organization.finance.read", "organization.schools.manage", "business_units.read", "business_units.manage", "business_units.users.manage", "business_units.settlement.approve", "business_units.settlement.pay", "pos.rejections.read", "finance.read", "students.read"},
    "foundation_financial_supervisor": {"organization.finance.read", "business_units.settlement.approve", "business_units.settlement.pay", "finance.read", "finance.payment.approve", "wallet.read", "wallet.topup.approve"},
    "foundation_auditor": {"organization.finance.read", "finance.read", "students.read", "wallet.read"},
    "platform_super_admin": {"platform.tenants.manage"},
}


def initialize_rbac_catalog() -> None:
    """Idempotently create global roles and permissions; no user is granted a role."""
    with Session(db.engine, expire_on_commit=False) as session, session.begin():
        permissions = {
            row.code: row
            for row in session.execute(select(Permission)).scalars()
        }
        for code, description in PERMISSION_CATALOG.items():
            if code not in permissions:
                row = Permission(code=code, description=description)
                session.add(row)
                permissions[code] = row
        roles = {row.code: row for row in session.execute(select(Role)).scalars()}
        for code in ROLE_GRANTS:
            role_scope = "platform" if code.startswith("platform_") else "global"
            if code not in roles:
                row = Role(code=code, name=code.replace("_", " ").title(), scope=role_scope, is_system=True)
                session.add(row)
                roles[code] = row
            elif roles[code].is_system:
                roles[code].scope = role_scope
        session.flush()
        for role_code, grants in ROLE_GRANTS.items():
            role = roles[role_code]
            existing = {
                item.permission_id: item
                for item in session.execute(select(RolePermission).where(RolePermission.role_id == role.id)).scalars()
            }
            desired_ids = {permissions[permission_code].id for permission_code in grants}
            for permission_id, assignment in existing.items():
                if permission_id not in desired_ids:
                    session.delete(assignment)
            for permission_id in desired_ids - set(existing):
                session.add(RolePermission(role_id=role.id, permission_id=permission_id))


def _active_school_ids(session, user_id: str) -> set[str]:
    user = session.execute(
        select(User).where(User.id == user_id, User.status == "active")
    ).scalar_one_or_none()
    if user is None:
        raise UnauthorizedTenant("Active user not found")

    school_ids = set(session.execute(
        select(SchoolMembership.school_id)
        .join(School, School.id == SchoolMembership.school_id)
        .outerjoin(Organization, Organization.id == School.organization_id)
        .where(
            SchoolMembership.user_id == user_id,
            SchoolMembership.status == "active",
            School.status == "active",
            or_(School.organization_id.is_(None), Organization.status == "active"),
        )
    ).scalars())
    org_school_ids = session.execute(
        select(School.id)
        .join(OrganizationMembership, OrganizationMembership.organization_id == School.organization_id)
        .join(Organization, Organization.id == OrganizationMembership.organization_id)
        .where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.status == "active",
            Organization.status == "active",
            School.organization_id.is_not(None),
            School.status == "active",
        )
    ).scalars()
    school_ids.update(org_school_ids)
    return school_ids


def accessible_school_ids(user_id: str) -> set[str]:
    with Session(db.engine, expire_on_commit=False) as session:
        return _active_school_ids(session, user_id)


def resolve_active_school(user_id: str, requested_school_id: str | None = None) -> str:
    """Return a school ID only after checking active direct/org membership."""
    with Session(db.engine, expire_on_commit=False) as session:
        allowed = _active_school_ids(session, user_id)
        if requested_school_id:
            if requested_school_id not in allowed:
                raise UnauthorizedTenant("User is not authorized for the requested school")
            return requested_school_id
        if len(allowed) == 1:
            return next(iter(allowed))
        if len(allowed) > 1:
            raise TenantSelectionRequired("Select one of the user's authorized schools")
        raise UnauthorizedTenant("User has no active school membership")


def has_permission(user_id: str, school_id: str, permission_code: str) -> bool:
    """Check effective user permission within an explicitly selected school.

    Membership-level grants/denials override the role's global grant. Every
    lookup is scoped by user and school; missing roles/permissions deny access.
    """
    with Session(db.engine, expire_on_commit=False) as session:
        school = session.execute(
            select(School)
            .outerjoin(Organization, Organization.id == School.organization_id)
            .where(
                School.id == school_id,
                School.status == "active",
                or_(School.organization_id.is_(None), Organization.status == "active"),
            )
        ).scalar_one_or_none()
        user = session.execute(
            select(User).where(User.id == user_id, User.status == "active")
        ).scalar_one_or_none()
        permission = session.execute(select(Permission).where(Permission.code == permission_code)).scalar_one_or_none()
        if school is None or user is None or permission is None:
            return False

        direct = session.execute(select(SchoolMembership).where(
            SchoolMembership.school_id == school_id,
            SchoolMembership.user_id == user_id,
            SchoolMembership.status == "active",
        )).scalar_one_or_none()
        if direct:
            override = session.get(MembershipPermission, (direct.id, permission.id))
            if override is not None:
                return bool(override.granted)
            role = session.execute(select(Role).where(
                Role.code == direct.role_key,
                ((Role.scope == "global") | ((Role.scope == "school") & (Role.school_id == school_id))),
            ).order_by(Role.school_id.is_not(None).desc())).scalars().first()
            if role:
                grant = session.get(RolePermission, (role.id, permission.id))
                if grant:
                    return True

        if school.organization_id:
            organization_membership = session.execute(select(OrganizationMembership).where(
                OrganizationMembership.organization_id == school.organization_id,
                OrganizationMembership.user_id == user_id,
                OrganizationMembership.status == "active",
            )).scalar_one_or_none()
            if organization_membership:
                role = session.execute(select(Role).where(
                    Role.code == organization_membership.role_key,
                    ((Role.scope == "global") | ((Role.scope == "organization") & (Role.organization_id == school.organization_id))),
                ).order_by(Role.organization_id.is_not(None).desc())).scalars().first()
                if role and session.get(RolePermission, (role.id, permission.id)):
                    return True
        return False


def has_platform_permission(user_id: str, permission_code: str) -> bool:
    """Platform administration is separate from every school membership."""
    with Session(db.engine, expire_on_commit=False) as session:
        statement = (
            select(PlatformRoleAssignment.id)
            .join(User, User.id == PlatformRoleAssignment.user_id)
            .join(Role, Role.code == PlatformRoleAssignment.role_key)
            .join(RolePermission, RolePermission.role_id == Role.id)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(
                User.id == user_id,
                User.status == "active",
                PlatformRoleAssignment.status == "active",
                Role.scope == "platform",
                Permission.code == permission_code,
            )
        )
        return session.execute(statement).first() is not None
