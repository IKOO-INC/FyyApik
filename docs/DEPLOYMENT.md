# Deployment

## Current prototype
Vercel preview is available for the legacy Flask portal. It uses ephemeral `/tmp` JSON and is not a production deployment. Do not promote it for school or financial records. Vercel requires a configured `SECRET_KEY`.

## Relational foundation setup (not yet the portal runtime)
1. Provision PostgreSQL in a reviewed environment; credentials remain in secret storage.
2. Set `DATABASE_URL` as a sensitive environment variable (PostgreSQL URL; Psycopg 3 driver).
3. Install requirements and run `flask --app app db upgrade` in the controlled deployment step.
4. Run `flask --app app seed-rbac` to add only baseline role/permission definitions (it grants no user memberships).
5. Verify `flask --app app db check`, backup/restore and PostgreSQL trigger behavior.
5. Only after migrating all auth/route/data flows and validating tenant isolation should the application switch from JSON demo to PostgreSQL.

Do not apply migrations to an unreviewed production database or copy demo records into production. Gunicorn, persistent PostgreSQL, monitoring and rollback policy remain to be configured. No secrets are documented here.
