# Deployment

## Current prototype
Vercel preview is available for the legacy Flask portal and is not a production deployment. Vercel requires a configured `SECRET_KEY`.

The legacy application-state store can optionally use MongoDB Atlas through PyMongo. In Vercel, set `MONGODB_URI` to the Atlas SRV connection URI as a **Sensitive** environment variable and set `MONGODB_DATABASE` only if a name other than `fyyapik` is desired. `MONGODB_MIGRATION_DATABASE` defaults to `fyyapik_migration_snapshot` for non-destructive SQL snapshots. The current project URI is not configured; do not paste it into chat. A blank `MONGODB_URI` leaves the local/temporary JSON fallback active. The application never logs the URI and fails closed with HTTP 503 if a configured Atlas connection fails; it will not silently split writes between Atlas and `/tmp` JSON.

The optional Mongo adapter seeds its single `application_state` document from the repository's demo JSON only when that document does not exist. It does not import or merge local JSON edits. Request writes use revision compare-and-swap to prevent concurrent requests from silently overwriting each other; a conflict returns HTTP 409. This single-document legacy store has MongoDB's 16 MB document limit and is **not** the production financial ledger or a replacement for the relational schema.

## Relational setup for BUMM Client (incremental, gated)

The new `/bumm` interface uses the relational schema and remains separate from legacy JSON admin pages. The API is disabled by default. Enabling it against a disposable SQLite database is suitable only for local UI checks; do not enable it for live financial use without PostgreSQL validation, backups, production migration review, and a tested rollback/forward-fix plan. POS simulator stays forcibly disabled on Vercel.
1. Provision PostgreSQL in a reviewed environment; credentials remain in secret storage.
2. Set `DATABASE_URL` as a sensitive environment variable (PostgreSQL URL; Psycopg 3 driver).
3. Install requirements and run `flask --app app db upgrade` in the controlled deployment step.
4. Run `flask --app app seed-rbac` to add only baseline role/permission definitions (it grants no user memberships).
5. Run `flask --app app mongo-snapshot` to preview SQL table counts. After reviewing the source and setting Atlas secrets, `flask --app app mongo-snapshot --write [--legacy-file <reviewed-json>]` creates a non-destructive, checksum-verified snapshot in a separate Mongo database. This does **not** make MongoDB the runtime database.
6. Verify `flask --app app db check`, backup/restore and PostgreSQL trigger behavior.
7. Only after migrating all auth/route/data flows and validating tenant isolation should the application switch from the JSON demo to a transactional persistent backend.

Do not apply migrations to an unreviewed production database or copy demo records into production. Gunicorn, persistent PostgreSQL, monitoring and rollback policy remain to be configured. No secrets are documented here.
