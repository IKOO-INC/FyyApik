# FyyApik — Product Overview

**Positioning:** One Integrated Platform for Every School.

FyyApik is a Flask-based school-management prototype being evolved toward a multi-tenant Education ERP. The current repository contains a server-rendered student/admin portal and a JSON demo store; the new relational layer is an incremental foundation and is not yet wired into those legacy routes.

## Current verified capabilities
- Student/admin demo authentication, role-separated dashboards, CSRF protection, session expiry/revocation and private-response cache controls.
- Student bills, savings, infaq and manual top-up demonstration flows in the legacy JSON portal.
- Admin verification screen for demo top-up requests.
- SQLAlchemy relational foundation for organizations, schools, users, memberships, roles, students, wallets, requests, wallet transactions and double-entry journals.
- Tested relational wallet top-up service with tenant-scoped foreign keys, approval roles, idempotency and balanced postings.

## Explicitly not complete
Production identity and database integration, tenant-aware web controllers, school onboarding, academic CRUD, attendance/grades, parents/teachers, RFID, canteen, payment gateways, full accounting, backup and disaster recovery. Existing JSON demo records are not verified school records or financial balances.

## Product invariants
1. Derive tenant access from an active membership; never trust a browser-supplied school ID.
2. Wallet writes must be atomic, idempotent and auditable.
3. Posted journals balance and are immutable; corrections use reversals.
4. Demo data, simulation and unverified payment requests must be labelled as such.
5. Keep Flask and migrate incrementally; preserve existing data until a reviewed migration is run.
