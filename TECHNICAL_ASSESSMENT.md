# Technical Assessment — FyyApik

Audit baseline: branch `arena/a90c01e1-fyyapik`, commit `7326a42`.

## 1. Existing architecture
- Flask 3.1.3 / Jinja2, Python 3.12 selected by `.python-version` (local sandbox interpreter is Python 3.11.2).
- `app.py` owns Flask routes, auth, business logic, and persistence; root `main.py` exposes the same Flask application to Vercel's native Flask adapter.
- Server-rendered HTML uses Bootstrap and existing `public/static/style.css`, `portal.css`, and `app.js`; no separate frontend framework.
- Vercel project uses the Flask framework preset with native path handling; no custom rewrite shim is used.

## 2. Current data model
`data/db.json` is a schema-version-1 document with `users`, `students`, `transactions`, `announcements`, `bills`, `payments`, `savings_transactions`, and `infaq_transactions`. There are 2 demo users, 6 students, 4 wallet transactions, 1 announcement, and 12 bills. Links are string IDs only; there are no database-enforced foreign keys, indexes, migrations, or atomic cross-process writes. Existing seed data is retained.

## 3. Existing functional modules
- Role-specific login (`/`, `/admin/login`), student wallet/dashboard and services, top-up demo, bills/cart/checkout, installments, savings, infaq, profile, school notices.
- Admin dashboard, student list, student wallet deposit/withdraw endpoint, transaction history and balance lookup.
- Basic student search/detail and student transaction APIs.
- These are prototype functions, not the full school/finance ecosystem described in the master brief.

## 4. Broken/incomplete behavior and root causes
- Logout currently clears Flask's session, but there is no authenticated-response cache policy or explicit session expiry. Browser back/restore can therefore show a cached dashboard and look like login persisted; the endpoint also lacks logout-specific regression coverage.
- The student home template puts every service shortcut on the dashboard, making the dashboard duplicate the navigation and visually noisy.
- Several legacy templates contain placeholder/hard-coded statistics and links; the catch-all route renders a generic placeholder with HTTP 200, so a URL can look like a page exists without a real feature handler.
- Academic page is only a student identity summary. There are no CRUD/attendance/grades/schedule operations.
- Top-up immediately credits demo balance and says it is simulated; this is not payment processing. No cashier/catalog, parent portal, finance workflow, general ledger, audit history, exports, or approval workflow exists.

## 5. Security risks
- Default `SECRET_KEY` is a known development string if deployment configuration omits it.
- No CSRF tokens for state-changing forms/API requests.
- No configured server-side session lifetime; login does not set a deliberate expiry.
- JSON writes are protected only by a process-local lock and atomic file replace, not a transaction across serverless instances. Vercel `/tmp` is ephemeral and isolated per function instance.
- There are no active/disabled-user checks, audit log, idempotency keys, or proper accounting ledger. Role checks cover current admin/student endpoints but only model two roles.
- Demo credentials and personal records are present in the seed file; they must not be used as real production accounts/data.

## 6. Integration issues
- There is no persistent database/payment gateway/email/SMS/QR/cashier integration.
- Vercel deployment currently builds successfully, but its prototype JSON persistence does not survive instance changes reliably.
- Some HTML routes are legacy/static or fall through to the placeholder page instead of a feature-specific backend.

## 7. Recommended improvements
1. Fix and prove authentication/logout first: expiring sessions, CSRF, no-store headers on private pages, disabled-account handling, and role-isolation tests.
2. Simplify the student dashboard to essential current data; keep service navigation in grouped, collapsible sidebar sections; remove the separators shown in `temel.png`.
3. Replace JSON writes with a normalized persistent relational schema and controlled data-preserving migration before real student/financial use.
4. Separate modules into Flask blueprints/services and centralize wallet ledger posting with idempotency and atomic transactions.
5. Implement academic CRUD, attendance and grades; then wallet/cashier/parent workflows; then finance approvals, double-entry journals, reconciliation and reports.
6. Add a role/permission matrix, audit logs, exports and end-to-end integration tests. Do not market prototype-only functions as real transactions.

## 8. Prioritized roadmap
- Phase 1 — Discovery: completed by this assessment.
- Phase 2 — Authentication/session/CSRF/RBAC hardening: current implementation step.
- Phase 3 — Persistent relational database, migration and audit-safe ledger: required before real money or sensitive production data.
- Phase 4 — Academic management CRUD and schedules/attendance/grades.
- Phase 5 — Wallet, top-up request/approval, cashier, refunds and parent views.
- Phase 6 — School finance, approvals, journal entries and reconciliation.
- Phase 7 — Reporting/export, dashboards and notices.
- Phase 8 — security/performance review and end-to-end acceptance testing.

This assessment is intentionally explicit about scope: the current Vercel-ready prototype is not yet a production-ready school/financial system. No claim of completed enterprise modules is made.

## Phase 2 implementation notes (current working tree)
- Added an 8-hour sliding Flask session lifetime, logout revocation via per-user session version, strict secure-cookie detection on Vercel, role/account activity checks, CSRF validation for unsafe methods, and `no-store` headers for authenticated responses/logout.
- Reworked the student sidebar into compact expandable groups and removed the duplicate service-tile wall from the student dashboard. The attached screenshot's top-bar divider/bottom rule and logout-button border were removed.
- Changed top-up from immediate simulated credit to a persisted request. Admins now have an explicit verify/reject queue; approval writes a linked wallet transaction and a resolved request cannot credit twice.
- Added JSON schema v2 with a data-preserving `topup_requests` migration. This is still a JSON prototype, not cross-instance transactional persistence.
- Regression coverage was extended for CSRF, logout invalidation/cache policy, secure Vercel cookie flags, role-specific sign-in, manual top-up approval/rejection, double-approval prevention, student/admin isolation, schema migration, and current dashboard navigation. Final verification: 13 tests pass; `py_compile` and `git diff --check` pass.

Remaining high-risk gaps are unchanged: persistent relational DB, multi-role permissions, real payment integrations, cashier/parent portal, complete academic CRUD, finance double-entry and reports. Those require subsequent phases and cannot honestly be called complete in this pass.

## Phase 3 foundation work (current working tree)
- Added Flask-SQLAlchemy, Flask-Migrate/Alembic and Psycopg 3 without replacing Flask. The Vercel and local JSON page routes deliberately remain on the demo adapter until the migration is reviewed and connected end-to-end.
- Added normalized organization/school membership, relational identity, scoped roles/permissions, students, wallets, top-up requests and double-entry journal schema, with tenant-composite foreign keys and immutable records.
- Added active-school resolution, fail-closed RBAC checks, permission overrides, idempotent RBAC catalog seeding and an isolated relational wallet-top-up service. Its SQLAlchemy transaction is atomic and records a balanced Dr cash / Cr student-wallet-liability posting; SQL-level approval is role-scoped and duplicate processing is rejected.
- SQLite migrations were applied to temporary development databases and `flask db check` reported no model drift. PostgreSQL-specific deferred triggers were not executed because no PostgreSQL/Supabase project is connected.
- Added explicit student-account links and a versioned relational wallet API: email/password session with active-school selection, linked-wallet/posted-transaction reads, idempotent pending top-up creation, school-scoped approval/rejection, and RBAC checks. API routes are feature-gated off by default; no legacy records are copied.
- The relational test suite covers cross-tenant references and requests, active-school selection, role separation, CSRF, idempotency, linked-wallet API flow, balanced journal and immutability. Current complete suite: 22 tests pass; Python compile and diff checks pass.
- This remains an incremental slice, not a full portal migration. Existing page login, dashboards, bills, profile, savings and demo balances still use JSON; only new `/api/v1` endpoints use relational auth and services when explicitly enabled. Do not set `DATABASE_URL` and assume all legacy routes switched to Postgres.
