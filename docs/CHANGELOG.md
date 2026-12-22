# Changelog

## Unreleased — 2026-12-21
- Added Flask-SQLAlchemy, Flask-Migrate and Psycopg 3 foundation while keeping Flask.
- Added normalized organization/school/user/membership/role/permission/platform-role/student/wallet/top-up/ledger models and tenant-aware constraints.
- Added Alembic migrations for the relational schema and PostgreSQL deferred balanced-journal/posted-record guards.
- Added RBAC permission catalog, active school selection and relational wallet top-up services with integer amounts, idempotency, role enforcement and accounting journal posting.
- Added explicit user-to-student/guardian links and a feature-gated `/api/v1` relational wallet API for authenticated wallet reads, idempotent top-up requests, and tenant-scoped approval/rejection.
- Added SQLite integration and regression coverage (22 tests). The API is disabled by default; legacy web pages remain on the JSON demo store and no production database migration was performed.
