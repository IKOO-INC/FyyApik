# FyyApik Project Status

Updated 2026-12-21.

## Completed in repository
- Initial codebase audit and prioritized roadmap (`TECHNICAL_ASSESSMENT.md`).
- Demo session/CSRF/logout hardening and dashboard/navigation cleanup.
- Manual demo top-up request/verification flow in JSON mode, explicitly not real payment.
- SQLAlchemy/Alembic relational base for organizations, schools, users, memberships, permission catalog, roles, students, wallets, top-up records and accounting journals.
- Tenant resolution and active-school selection helpers, role grants/denials, fail-closed permission checks and separate platform-role assignments.
- Tenant-scoped relational top-up service and feature-gated versioned wallet API with relational email/password sessions, school membership checks, explicit student-account links, CSRF, scoped reads and idempotent balanced posting. The API is separate from legacy pages and disabled unless `FYYAPIK_RELATIONAL_API_ENABLED=true`.
- SQLite migration chain applied and checked locally, including student-account links; baseline RBAC seed is idempotent. PostgreSQL-specific deferred triggers remain unverified on PostgreSQL.
- Tests cover the existing portal plus relational API authentication, tenant selection, cross-tenant denial, CSRF, approval and wallet posting (21 total tests in the current suite).

## Blockers to production
- Existing web pages and their authentication still use JSON and are not tenant-aware; the new relational API is a separate, opt-in wallet slice, not a portal-wide backend switch.
- No connected PostgreSQL/Supabase project (`Supabase list_projects` returned no projects); no external schema migration or persistent backend has been provisioned.
- PostgreSQL-specific trigger SQL is authored but untested on PostgreSQL.
- No verified data migration, restore-tested backup, real payment gateway, RFID reader/card, academic CRUD or full ERP modules.

## Immediate sequence
1. Review schema and trigger migrations against a temporary PostgreSQL instance; test API rate limits and audit/monitoring before any external enablement.
2. Build an additive legacy data export/import with dry-run, explicit mapping, source checksums and financial reconciliation; leave sample balances unposted pending review.
3. Add a relational portal UI and provision/test verified accounts, memberships and student links before routing any existing login/page through relational records.
4. Port remaining student billing/profile flows using relational transactions; retire JSON writes only after parity and data-reconciliation tests.
5. Continue student/guardian/teacher/academic, attendance, RFID/canteen, accounting/reporting modules with cross-tenant regression coverage.
