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
- `/admin/siswa/tambah`: dedicated student-account creation page; new accounts start with a zero wallet balance.
- `/admin/siswa`: dedicated student directory page.
- `/admin/transaksi-dompet`: separate deposit/withdraw transaction form.
- `/admin/transaksi`: separate transaction history page.
- `/admin/topup`: manually verify or reject pending student top-up requests; approval posts one linked wallet transaction and cannot be applied twice.
- `/dompet/cek-saldo`: admin-only student balance lookup.
- `/admin/fitur`: expanded screenshot-driven school admin hub for configuration, academic setup/grades/promotions, KBM journals, manual attendance/shifts/activities, wallet mass transactions/limits/cash shifts, manual expenses/reconciliation, savings, staff/student account management, library, BUMM registry and gallery slider.
- `/admin/keuangan`: admin invoice/SPP issue, discount/fine snapshots, installment/partial receipts and printable payment receipts.
- `GET /api/students?q=...`, `GET /api/students/<student_id>` (admin session required), and `POST /api/admin/transactions` (admin session required).

## BUMM Client and Bumm Admin

- `/bumm/login`: dedicated login for a BUMM Client account (separate from school admins and students).
- `/bumm`: client portal for recording sales and viewing that client's sales balance and transaction history.
- `/bumm/admin`: admin-only Bumm Admin workflow to create client accounts, review login activity and balances, and record withdrawals. Withdrawals are auditable negative transactions; prior sales are not deleted.
- `/bumm/operations`: the separate relational BUMM operations prototype. Its APIs remain feature-gated and require a migrated SQL database and RBAC catalog.

The JSON-backed client sales workflow is a lightweight prototype; client-reported entries are not a verified POS or production financial ledger. See `docs/BUMM_POS.md` for the relational POS route contracts and limitations.

## Relational multi-tenant foundation (in progress)

The project includes Flask-SQLAlchemy/Alembic models for organizations, schools, users, memberships, roles/permissions, student-account links, students, wallets, POS, refunds, merchant settlement, limit audits, and double-entry journal records. Feature-gated `/api/v1` APIs include wallet flows and BUMM Client workflows. They are disabled by default and return 404 unless `FYYAPIK_RELATIONAL_API_ENABLED=true`; enable only after provisioning verified relational users/memberships/ledgers and completing operational rate limiting/monitoring. Migrations are additive; PostgreSQL is configured through `DATABASE_URL` and the Psycopg 3 driver. Local schema commands:

```bash
flask --app app db upgrade
flask --app app db check
flask --app app seed-rbac
```

Important: existing web routes and login still use the JSON demonstration store. These commands create the relational schema/catalog but do not migrate or switch portal data. See `docs/PROJECT_STATUS.md` and `docs/TENANT_ISOLATION.md` before considering any production use.

## Data reset and deployment notes

`data/db.json` starts with an empty schema-version-4 state, including empty BUMM client and transaction lists plus default-empty administrative module collections. New installations therefore start without business records. Schema upgrades add missing fields but preserve existing records; MongoDB domain collections/documents and an existing `application_state` document are never cleared by application startup. Existing records are skipped rather than overwritten.

The bootstrap administrator is hardcoded in `app.py` as `admin` / `FYY` and is not stored as a student/business data record. It can enter `/admin/login` and create students, who start with zero balance and receive their own username/password; admins can then add wallet transactions through `/admin/siswa`. No student account is present by default. The bootstrap password is intentionally weak and must not be used for a real/public school system.

On Vercel, `MONGODB_URI` is required; PyMongo stores the application state in `MONGODB_DATABASE` (default `fyyapik`) under `application_state`. The first request adds any missing state fields without deleting existing business records. Request updates use optimistic revision checks and can return 409 during simultaneous edits. This single-document legacy adapter is a demo store, not a production financial ledger. The experimental SQLAlchemy APIs remain disabled on Vercel and are not the current portal persistence path; top-ups, bills, savings, and infaq remain simulations and must not process real funds.

`/develop/db-migrate` and `/develop/db-seed` have been removed so the old demo records cannot be loaded again. `/develop/db-schema` remains a temporary CSRF-protected schema-only tool; its POST creates missing Mongo collections/indexes but inserts no documents. Remove that route after setup. `flask --app app mongo-snapshot` previews SQL tables; `--write` creates a separate non-destructive snapshot, not a runtime cutover. Keep `MONGODB_URI` and `CLOUDINARY_URL` as Sensitive Vercel variables and never store their values in Git. Cloudinary is used for persistent production logo/gallery uploads; when absent, uploads are disabled on Vercel instead of writing to ephemeral disk.
