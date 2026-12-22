# FyyApik Architecture

## Existing runtime
- Python / Flask app and route handlers live in `app.py`; `main.py` exposes that same Flask app to Vercel's native Flask adapter.
- Vercel project framework is set to Flask. Requests use Flask's original URL paths directly; no custom rewrite shim or path-restoration middleware is used.
- Legacy routes read/write `data/db.json` locally and `/tmp/fyyapik-db.json` on Vercel. This remains a demo-only store.

## Relational foundation
- `database.py`: Flask-SQLAlchemy schema and tenant-composite foreign keys.
- `migrations/`: Alembic/Flask-Migrate schema history.
- `rbac.py`: active tenant resolution, role-permission catalogue and effective permission checks.
- `wallet_service.py`: independent transactional SQLAlchemy unit-of-work for top-up requests and wallet journal posting.
- PostgreSQL is the intended persistent backend; SQLite is used for local migration/dev and tests.

## Current boundary
The relational schema/services are not yet connected to the existing login or templates. Do not infer that setting `DATABASE_URL` automatically migrates or switches runtime traffic. A later phase must migrate/reconcile data, move auth to relational identities and update controllers to use the services before using the database for live operations.

## Request/data flow target
Flask controller -> authenticate user -> resolve active school from memberships -> check permission -> service-layer transaction -> PostgreSQL constraints/locking -> audit/ledger records -> response. Templates do not own balances or tenant authority.

## Architecture decisions
- Preserve Flask and server-rendered UI for now.
- SQLAlchemy + Alembic because durable relational constraints and migrations are needed; Psycopg 3 is the PostgreSQL driver.
- Keep financial amounts as integer currency units (whole Rupiah for IDR); never float.
- Add PostgreSQL deferred journal-balance/immutability triggers; SQLite uses ORM event validation in automated tests.
