# FyyApik

A Flask/Jinja school and wallet prototype with a student/nasabah portal and a separate Admin portal. **Siswa and Nasabah are the same account identity**: `/` is the Siswa/Nasabah login, while `/admin/login` is the separate Admin login. Authenticated users land on their role-specific dashboard.

## Run locally

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5000. Flask binds to `0.0.0.0:5000`.

## Login routes and demo accounts

- `/` is the Siswa/Nasabah login form.
  - Siswa/Nasabah: `siswa01` / `siswa123`
- `/admin/login` is the separate Admin login.
  - Admin: `admin` / `admin123`
- `/siswa/dasboard` is the student/nasabah dashboard.
- `/admin/dasboard` is the school admin dashboard (`/admin/dashboard` is also accepted).

These are prototype credentials, not for a live school system. Sessions have an eight-hour sliding lifetime and logout revokes the current per-user session version; state-changing forms and endpoints require CSRF tokens, and authenticated responses are sent with no-store cache headers. Set a strong `SECRET_KEY` in production; the app now refuses to start on Vercel without it.

## Student/Nasabah portal

After login, `/siswa/dasboard` opens the student/nasabah dashboard. The dashboard now exposes visible quick links to top-up, SPP & tagihan, wallet/payment history, installments, savings, infaq, academics, profile, and school announcements; the sidebar keeps the same destinations. `/siswa/spp` opens monthly/SPP bills, while `/siswa/daftar-tagihan` provides monthly and other-bill filters. `/siswa`, `/siswa/home`, `/nasabah`, and `/user` remain compatible aliases. The portal uses the existing shared application shell and responsive dashboard components.

- `/siswa/wallet`: current balance, spending limits, top-up and transaction history.
- `/siswa/wallet/top_up`: submit a top-up request from Rp 15.000 to Rp 5.000.000. It remains pending and does not credit the wallet until an admin verifies receipt under `/admin/topup`; this is manual verification, not a payment gateway.
- `/siswa/daftar-tagihan`: monthly/non-monthly bill lists, session cart, and wallet checkout; insufficient balance is rejected.
- `/siswa/riwayat-pembayaran`: completed bill payments and installments.
- `/siswa/angsuran`: pay an eligible bill in partial amounts.
- `/siswa/tabungan`: demo savings deposit/withdrawal and history.
- `/siswa/infaq`: demo infaq deducted from wallet balance.
- `/siswa/profile`: student contact details and parent/guardian details.
- `/siswa/pendidikan`, `/siswa/notifications`: education summary and published notices.

## Admin portal

- `/admin/dasboard`: student count, combined wallet balance, recent transactions.
- `/admin`: redirects to the appropriate admin dashboard when signed in, or to `/admin/login` otherwise.
- `/admin/siswa`: student directory, deposit/withdraw form, and legacy-store student account creation. New demo accounts start at zero balance and require a secure initial password.
- `/admin/transaksi`: transaction history.
- `/admin/topup`: manually verify or reject pending student top-up requests; approval posts one linked wallet transaction and cannot be applied twice.
- `/dompet/cek-saldo`: admin-only student balance lookup.
- `GET /api/students?q=...`, `GET /api/students/<student_id>` (admin session required), and `POST /api/admin/transactions` (admin session required).

## BUMM Client (relational, feature-gated)

`/bumm` includes school-scoped unit/member setup, products and stock, relational student account provisioning, wallet limits and audit, sales reporting, foundation-level aggregates, merchant settlement records, full wallet refunds, and browser-printable receipts. It requires the relational API gate, a migrated SQL database, and the RBAC catalog. Refunds are full-sale only and are blocked if unpaid merchant payables cannot cover them. Settlement payments are manually attested and not bank-verified; browser printing is not thermal hardware.

See `docs/BUMM_POS.md` for route contracts, migration order, limitations, and local setup.

## Relational multi-tenant foundation (in progress)

The project includes Flask-SQLAlchemy/Alembic models for organizations, schools, users, memberships, roles/permissions, student-account links, students, wallets, POS, refunds, merchant settlement, limit audits, and double-entry journal records. Feature-gated `/api/v1` APIs include wallet flows and BUMM Client workflows. They are disabled by default and return 404 unless `FYYAPIK_RELATIONAL_API_ENABLED=true`; enable only after provisioning verified relational users/memberships/ledgers and completing operational rate limiting/monitoring. Migrations are additive; PostgreSQL is configured through `DATABASE_URL` and the Psycopg 3 driver. Local schema commands:

```bash
flask --app app db upgrade
flask --app app db check
flask --app app seed-rbac
```

Important: existing web routes and login still use the JSON demonstration store. These commands create the relational schema/catalog but do not migrate or switch portal data. See `docs/PROJECT_STATUS.md` and `docs/TENANT_ISOLATION.md` before considering any production use.

## JSON data store and deployment caveat

`data/db.json` is the prototype data source. It includes `users`, `students`, `transactions`, `announcements`, `bills`, `payments`, `topup_requests`, `savings_transactions`, and `infaq_transactions` (schema version 2). Locally, changes are written back to this file (or to `FYYAPIK_DATA_FILE` if set).

Vercel serverless filesystems are not durable. If `MONGODB_URI` is blank or unset, the prototype copies seed data to `/tmp/fyyapik-db.json`; this is temporary and can reset or diverge between function instances. If `MONGODB_URI` is set to a MongoDB Atlas SRV URI, PyMongo stores the legacy state as one versioned document in the `MONGODB_DATABASE` database (default `fyyapik`), collection `application_state`. It seeds only when that document is absent; it does not import or merge local JSON edits. Request updates use optimistic revision checks and may return 409 if two requests edit the same state concurrently. This single-document adapter is for preview/demo continuity, has MongoDB's document-size limit, and is not a production financial ledger. The Vercel runtime now requires `MONGODB_URI` and never falls back to a persistent SQLite/temporary JSON file. The experimental SQLAlchemy relational APIs remain disabled on Vercel until their services are ported to MongoDB collections; their local test/development implementation is not part of the deployed persistence path. Top-up, bills, savings and infaq in the legacy portal remain simulations and must not process real funds. `flask --app app mongo-snapshot` previews SQL tables; `--write` creates a non-destructive, checksum-verified MongoDB snapshot in a separate migration database. This does not switch runtime traffic or provide MongoDB transaction semantics. The temporary `/develop/db-migrate` page has no login by design, so remove it after the manual test. Its GET previews Atlas connectivity and JSON counts; its CSRF-protected POST seeds the JSON state only if `application_state` is absent, never overwrites existing Atlas state, and does not migrate SQL tables. `/develop/db-schema` previews then creates missing collections with JSON Schema validators and indexes derived from the current relational model metadata; it preserves existing collections/data and does not yet switch service code from SQLAlchemy. `/develop/db-seed` previews all collections, then on CSRF-protected POST creates schema only for collections not yet present and inserts one linked development fixture into each empty relational collection. Collections that already contain documents are skipped without changing their documents, validators, or indexes. It initializes `application_state` from the checked-in demo JSON only if that state document is absent, so the existing portal demo accounts can log in; existing documents are never replaced. The page has no login, is intended only for temporary development setup, and must be removed/disabled after use. All three routes use POST plus CSRF to mutate state and should be removed after the manual setup. Keep the Atlas URI in Vercel as a Sensitive `MONGODB_URI` variable, never in Git; set a strong `SECRET_KEY`, and replace demo accounts/data before any production use.
