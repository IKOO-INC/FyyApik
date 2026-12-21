# Testing

Run the complete test suite:
```sh
.venv/bin/python -m unittest discover -s tests -v
```

Tests cover legacy login/session/CSRF/logout/dashboard/demo finance, relational migration metadata via SQLite, tenant-scoped wallet foreign keys, idempotency, role authorization, top-up approve/reject/double processing, balanced journal posting and posted-record immutability. SQLite foreign keys are enabled in relational tests.

The PostgreSQL-only deferred trigger migration has not been exercised against a live PostgreSQL server because no Supabase project/database is connected. SQLite success is not a substitute for PostgreSQL integration, concurrency, load, Vercel runtime, backup restore, RFID hardware or payment-gateway testing.
