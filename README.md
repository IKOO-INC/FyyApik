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

- `/` is the Siswa/Nasabah login form. There is no default student account; create one in `/admin/siswa` first.
- `/admin/login` is the separate Admin login.
  - Initial administrator (hardcoded bootstrap account): `admin` / `FYY`
- `/siswa/dasboard` is the student/nasabah dashboard.
- `/admin/dasboard` is the school admin dashboard (`/admin/dashboard` is also accepted).

`admin` / `FYY` is a deliberately simple bootstrap credential requested for this fresh demo; it is unsafe for public production and should be replaced with managed credentials before real use. Sessions have an eight-hour sliding lifetime; state-changing forms and endpoints require CSRF tokens, and authenticated responses are sent with no-store cache headers. Set a strong `SECRET_KEY`; the app refuses to start on Vercel without it.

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

## Data reset and deployment notes

`data/db.json` is now a clean schema-version-3 state: users, students, transactions, announcements, bills, payments, top-ups, savings, and infaq all start empty. Old version-1/2 demo state is intentionally cleared on the first read after deployment. For MongoDB, that one-time reset also removes documents from the SQLAlchemy-derived domain collections while keeping their collection definitions/indexes; the `application_state` document is replaced with the empty state. This reset is destructive by design for the fresh-start release.

The bootstrap administrator is hardcoded in `app.py` as `admin` / `FYY` and is not stored as a student/business data record. It can enter `/admin/login` and create students, who start with zero balance and receive their own username/password; admins can then add wallet transactions through `/admin/siswa`. No student account is present by default. The bootstrap password is intentionally weak and must not be used for a real/public school system.

On Vercel, `MONGODB_URI` is required; PyMongo stores the application state in `MONGODB_DATABASE` (default `fyyapik`) under `application_state`. The first request applies the one-time fresh-start migration to old state, then writes and retains new admin-entered data. Request updates use optimistic revision checks and can return 409 during simultaneous edits. This single-document legacy adapter is a demo store, not a production financial ledger. The experimental SQLAlchemy APIs remain disabled on Vercel and are not the current portal persistence path; top-ups, bills, savings, and infaq remain simulations and must not process real funds.

`/develop/db-migrate` and `/develop/db-seed` have been removed so the old demo records cannot be loaded again. `/develop/db-schema` remains a temporary CSRF-protected schema-only tool; its POST creates missing Mongo collections/indexes but inserts no documents. Remove that route after setup. `flask --app app mongo-snapshot` previews SQL tables; `--write` creates a separate non-destructive snapshot, not a runtime cutover. Keep `MONGODB_URI` as a Sensitive Vercel variable and never store it in Git.
