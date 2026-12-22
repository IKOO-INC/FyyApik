# BUMM Client and relational POS foundation

BUMM Client (`/bumm`) is a responsive Flask interface for school/foundation business-unit workflows. It is incremental—not a completed ERP or a physical payment-device integration.

## Implemented workflows

- create school-linked `retail` and `canteen` units; assign/reactivate unit members by role;
- create relational student accounts as a school administrator, including student record, login identity, school membership, zero-balance wallet, safe starting limits, and an admin audit reference; duplicate student numbers/emails conflict atomically;
- manage retail products and stock with immutable inventory movement records;
- view selected-school unit, member, product, recent-sale, and net sales summaries;
- view cross-school foundation aggregates only for an authorized active organization member with finance permission (aggregate-only, no student details);
- configure daily/weekly/per-transaction wallet limits by student number; preserve before/after audit history;
- enforce school-local daily, weekly (Monday through Sunday), and per-transaction spending limits at POS. A zero limit means unlimited. Rejected purchases create no wallet debit or sale;
- request merchant settlement against posted, unpaid sales, approve/reject, and manually attest payment by reference. Posting creates a balanced journal (Dr merchant payable `2300`, Cr cash `1000`) and cannot be repeated. The bank reference is **not** verified by a provider;
- issue a full, idempotent POS refund to the student wallet when unpaid merchant payables can cover it. It writes a balanced compensating journal, restores retail inventory, and records immutable refund history without mutating the original sale. Refunds are blocked when settled payables are insufficient;
- render browser-printable receipts and “Save as PDF” from the sale snapshot. This is not a thermal-printer integration.

Relational student provisioning uses the selected SQL school tenant and has separate credentials from the legacy JSON demo portal. Legacy admin pages can also create a demo-store student; that data is persistent only if its configured JSON/Atlas store is durable. Vercel blocks legacy student creation when its persistent Mongo store is not configured.

## API and setup

The BUMM APIs use the relational session cookie and CSRF protection, scoped to the validated active school. The relational API is disabled by default.

```sh
# Configure a reviewed PostgreSQL DATABASE_URL first
flask --app app db upgrade
flask --app app seed-rbac
FYYAPIK_RELATIONAL_API_ENABLED=1 flask --app app run
```

Relevant routes:

- `GET /api/v1/bumm/overview` — active-school dashboard and recent sales;
- `GET /api/v1/bumm/foundation/overview` — organization-scoped aggregates;
- `GET|POST /api/v1/admin/students` — list or provision relational students;
- `POST /api/v1/bumm/units`, `POST /api/v1/bumm/units/<id>/members`;
- `GET|POST /api/v1/bumm/units/<id>/products`, `POST /api/v1/bumm/units/<id>/products/<product_id>/restock`;
- `GET|POST /api/v1/bumm/units/<id>/settlements`, `POST /api/v1/bumm/settlements/<request_id>/(approve|reject|pay)`;
- `GET /api/v1/bumm/wallet-limits?student_number=...`, `POST /api/v1/bumm/wallet-limits`;
- `POST /api/v1/bumm/sales/<sale_id>/refund`, `GET /bumm/receipt/<sale_id>`;
- existing POS routes `GET /api/v1/pos/business-units`, `POST /api/v1/pos/purchases`, and `GET /api/v1/pos/rejections`.

For local simulator tests only, set both `FYYAPIK_RELATIONAL_API_ENABLED=1` and `FYYAPIK_POS_SIMULATOR_ENABLED=1`. The simulator remains forcibly disabled on Vercel. No real RFID transaction is supported.

## Database migrations and tests

Migrations currently extend through `d60007fdad88`:

- `7a44f970b11c` business units/POS;
- `965ab1c4d7e0` merchant settlements;
- `a121c4e88f90` wallet-limit audit;
- `b37b3d2085e1` weekly limit audit/enforcement;
- `c0a1e36f1990` immutable POS refund events;
- `d60007fdad88` relational student provisioning fields.

Fresh SQLite migration and automated service/API tests are part of local verification. PostgreSQL trigger behavior and row-lock/concurrency behavior have not been verified in this environment. Migration downgrades refuse to destroy refund, settlement, or limit audit data.

## MongoDB migration status

`flask --app app mongo-snapshot` previews the currently configured SQL database's tables/counts without writing. `--write` copies every reflected SQL table and an explicitly selected legacy JSON/Atlas state into run-specific collections in `MONGODB_MIGRATION_DATABASE`, then verifies row counts and hashes. It never deletes or rewrites the SQL source or existing Mongo collections. Use `--legacy-file` only for a reviewed source export; the repository demo seed is never copied implicitly.

This is a **staging snapshot**, not a runtime cutover. SQLAlchemy wallet/ledger/POS operations still require SQL for transactions, locks, and constraints. The Atlas URI is currently unconfigured, so no remote migration has been run. A full MongoDB-only runtime needs a separately designed transaction/repository rewrite, reconciliation, and production validation; do not switch `DATABASE_URL` to MongoDB.

## Still not implemented / externally blocked

- actual RFID/card-reader driver, device enrollment protocol, secure hardware authentication, and live device test (requires reader/vendor protocol and hardware);
- external bank/payment-provider verification or automated reconciliation;
- full MongoDB-only runtime cutover (snapshot tool is not a replacement backend).

Do not enable the POS simulator in production. Do not treat SQLite migration success as proof of PostgreSQL readiness, and do not mark a manually entered transfer reference as bank-verified.
