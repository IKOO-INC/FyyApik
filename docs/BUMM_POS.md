# BUMM Client and POS foundation

BUMM Client (`/bumm`) is a responsive Flask interface for the relational business-unit workflows described here. This is an incremental product surface, **not** a claim that FyyApik is a complete ERP or that payment hardware has been integrated.

## Implemented workflows

The client and relational API support:

- create school-linked business units (`retail` or `canteen`) and assign an initial manager;
- add/reactivate unit members with `admin`, `manager`, `cashier`, or `inventory_staff` roles, after validating their active school/foundation membership;
- create retail products with exact integer prices and initial stock, plus auditable restock movements;
- inspect units, assigned members, products, recent posted sales, sales totals, and same-day totals for the selected school;
- search one student by school-local student number, configure daily/weekly/per-transaction wallet limits, and retain immutable before/after audit records;
- request merchant settlement against posted, unpaid sales, approve/reject it, and let an authorized finance actor manually attest that payment was made by entering a transfer reference; this atomically records a balanced journal (debit merchant payable `2300`, credit cash `1000`) and prevents a second posting. The reference is not verified against a bank or payment provider;
- access POS simulator and rejection-monitoring API where explicitly enabled in local/dev environments.

Every workflow is scoped to the authenticated relational user's validated active school and permission/membership. The client does not display wallet balances in the limit editor. Monetary values are integer IDR units; zero wallet limit means unlimited. Settlement entries and limit-change audit records are retained and protected from mutation at the application layer; PostgreSQL migrations also install database triggers for these audit records.

## Client and API

- UI: `GET /bumm` (login through the relational session form inside the client).
- `GET /api/v1/bumm/overview` — unit summary, member roles, sales totals and latest sale rows.
- `POST /api/v1/bumm/units` — create unit under the active school's foundation.
- `POST /api/v1/bumm/units/<unit_id>/members` — add or reactivate a unit member.
- `GET|POST /api/v1/bumm/units/<unit_id>/products` — list/create retail products.
- `POST /api/v1/bumm/units/<unit_id>/products/<product_id>/restock` — add stock and a movement audit.
- `GET|POST /api/v1/bumm/units/<unit_id>/settlements` — view merchant availability/history and request settlement. Requests require `Idempotency-Key`.
- `POST /api/v1/bumm/settlements/<request_id>/(approve|reject|pay)` — authorized review or payment recording.
- `GET /api/v1/bumm/wallet-limits?student_number=...` and `POST /api/v1/bumm/wallet-limits` — read or update limits, retaining before/after audit history.
- Existing POS API: `GET /api/v1/pos/business-units`, `POST /api/v1/pos/purchases`, `GET /api/v1/pos/rejections`.

API calls use the relational session cookie and CSRF token. The relational API is disabled by default; set `FYYAPIK_RELATIONAL_API_ENABLED=1` only after the relational database has been migrated and configured. `flask --app app db upgrade` applies schema migrations, then `flask --app app seed-rbac` creates/updates the permission catalog and baseline grants. The BUMM client can load while the API is disabled, but cannot authenticate or save data until the feature gate is enabled.

For local POS simulator testing, set both flags:

```sh
FYYAPIK_RELATIONAL_API_ENABLED=1 FYYAPIK_POS_SIMULATOR_ENABLED=1 flask --app app run
```

The simulator is forcibly disabled when `VERCEL=1`; it is not a real RFID/card payment integration. Existing legacy admin pages still use their JSON demo store and are separate from the relational BUMM client login.

## Migrations and verification

- `7a44f970b11c` adds the original business-unit/POS schema.
- `965ab1c4d7e0` adds audited merchant settlement requests and PostgreSQL transition/delete guards.
- `a121c4e88f90` adds immutable wallet-limit audit history and PostgreSQL update/delete guards.

These revisions have been exercised by a full fresh SQLite `flask db upgrade`. Automated tests currently cover BUMM page/API, tenant-scoped unit/product/member flows, wallet-limit audit, settlement idempotency, approval/payment, balanced journal entries, and the existing POS/wallet flows. PostgreSQL trigger execution, row-lock concurrency, production data migration, and real Atlas/production connections are **not** verified here. Downgrades refuse to drop settlement or wallet-limit audit history once records exist.

## Still not implemented

- cross-school foundation dashboard/analytics (current dashboard is for the selected school);
- RFID/card reader bridge, registered-device authentication, or hardware payment;
- receipt printing;
- refund/reversal service (sales and posted journals remain immutable, so do not alter or fake reversals);
- automated reconciliation/settlement bank verification;
- weekly wallet-limit enforcement in the existing POS service (daily and per-transaction limits are enforced; weekly configuration is stored and audited but not yet enforced at purchase time).

Do not enable the simulator in production, and do not treat a locally applied SQLite migration as proof of a safe production upgrade.
