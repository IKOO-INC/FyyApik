# FyyApik Project Status

Updated 2026-12-21.

## Completed in repository
- Initial codebase audit and prioritized roadmap (`TECHNICAL_ASSESSMENT.md`).
- Demo session/CSRF/logout hardening and dashboard/navigation cleanup.
- Manual demo top-up request/verification flow in JSON mode, explicitly not real payment.
- SQLAlchemy/Alembic relational base for organizations, schools, users, memberships, permission catalog, roles, students, wallets, top-up records and accounting journals.
- Tenant resolution and active-school selection helpers, role grants/denials, fail-closed permission checks and separate platform-role assignments.
- Tenant-scoped relational top-up service with membership/role checks, idempotency and balanced immutable posting.
- SQLite migration chain applied and checked locally; baseline RBAC seed is idempotent. PostgreSQL-specific deferred triggers remain unverified on PostgreSQL.
- Tests for idempotency, tenant boundaries, school switching, actor roles, wallet posting and double-entry journal integrity (20 total tests in the current suite).

## Blockers to production
- Existing web routes/authentication still use JSON and are not tenant-aware.
- No connected PostgreSQL/Supabase project (`Supabase list_projects` returned no projects); no external schema migration or persistent backend has been provisioned.
- PostgreSQL-specific trigger SQL is authored but untested on PostgreSQL.
- No verified data migration, restore-tested backup, real payment gateway, RFID reader/card, academic CRUD or full ERP modules.

## Immediate sequence
1. Review schema and trigger migrations against a temporary PostgreSQL instance.
2. Build an additive legacy data export/import with dry-run, explicit mapping, source checksums and financial reconciliation; leave sample balances unposted pending review.
3. Move identity and session-version checks into PostgreSQL and wire verified active-school context to every route/API.
4. Port student/wallet flows using relational service transactions; retire JSON writes only after parity tests.
5. Continue student/guardian/teacher/academic, attendance, RFID/canteen, accounting/reporting modules with cross-tenant regression coverage.
