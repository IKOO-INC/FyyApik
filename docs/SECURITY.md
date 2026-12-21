# Security Status

Implemented in the demo portal: CSRF checks, secure session cookie options, eight-hour session lifetime, logout session-version revocation, disabled-user invalidation, no-store headers, server-side input validation for existing routes and no fake HTTP-200 placeholder modules.

Implemented in relational foundation: active tenant membership checks in RBAC helpers, fail-closed permissions, top-up service actor-role validation, composite tenant foreign keys, integer money, idempotency uniqueness, balance checks, and posted-journal immutability/balance enforcement (PostgreSQL migration plus SQLite ORM test guard).

Not completed: relational authentication integration, tenant-wide API/file/report authorization, production RLS, rate limiting, MFA, secret rotation, audit event pipeline, dependency scanning, security review, backup encryption, incident response and live PostgreSQL tests. Demo credentials and sample personal data remain in the seed file; keep the project in preview/demo mode.
