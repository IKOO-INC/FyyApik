# BUMM POS foundation (incremental implementation)

This document describes the first persisted POS workflow. It is **not** a claim that the full BUMM ecosystem or hardware integration is complete.

## Implemented data and workflow

The relational schema now includes organization/school-scoped `BusinessUnit`, `BusinessUnitMembership`, `Product`, `SalesTransaction`, `SalesItem`, `InventoryMovement`, and `PurchaseAttempt` records. Business units select either `retail` or `canteen` mode. Wallets support an optional per-transaction limit and a frozen state. Existing school ledger provisioning now includes the merchant-payable liability account (`2300`). The migration adds that account to existing schools without changing balances.

The POS service:

- requires an active cashier/manager/admin membership on the exact business unit and checks the student and wallet in the selected school;
- calculates retail totals from stored product prices, checks and decrements stock atomically, and saves item and stock-movement snapshots;
- accepts a positive manual amount only for canteen mode;
- checks active/frozen/blocked wallet states, available balance, per-transaction limits, and school-local daily limits (a limit of zero currently means unlimited);
- uses an idempotency key and a canonical request fingerprint, returning the original attempt for an exact retry and rejecting a reused key with different purchase details;
- on success, debits the student wallet and posts a balanced journal entry (debit student-wallet liability `2100`, credit merchant payable `2300`) in the same database transaction;
- on a known declined attempt, records a `PurchaseAttempt` only. A decline does not create a wallet transaction, journal entry, sale, or stock movement;
- treats sales, sales item snapshots, inventory movements, purchase attempts, wallet transactions, and posted journals as immutable audit records at the ORM layer. The migration additionally installs PostgreSQL update/delete guards for POS audit tables.

## API (relational API feature gate required)

The APIs use the existing relational session cookie and CSRF mechanism. All payment calls require an `Idempotency-Key` header.

- `GET /api/v1/pos/business-units` — active units assigned to the signed-in user.
- `POST /api/v1/pos/purchases` — POS simulator request. The unit's server-stored `pos_mode` selects the workflow. Canteen body: `business_unit_id`, `student_id`, `amount_minor`. Retail body: `business_unit_id`, `student_id`, and `items: [{"product_id": "...", "quantity": 1}]`; client totals are rejected.
- `GET /api/v1/pos/rejections` — rejected attempts for business units where the signed-in user has `admin` or `manager` membership. Optional `business_unit_id` and `limit` filters are supported.
- `GET /api/v1/wallet` — now includes configured daily, weekly, and per-transaction limits alongside the existing balance and history.

For local integration testing, both flags must be enabled:

```sh
FYYAPIK_RELATIONAL_API_ENABLED=1 FYYAPIK_POS_SIMULATOR_ENABLED=1 flask --app app run
```

The POS simulator is forcibly disabled when `VERCEL=1`, even if the environment flag is set. The response explicitly marks simulator transactions. No real RFID reader, secure card authentication, or device registration has been connected or tested.

## Migration and verification

Apply database changes with the existing Flask-Migrate workflow:

```sh
flask --app app db upgrade
```

The new revision is `7a44f970b11c`. A downgrade refuses to run while any new BUMM/POS table contains records, to avoid silently deleting audit or business data. The migration has been exercised against a fresh SQLite database; PostgreSQL-specific triggers and concurrent row-lock behavior still require PostgreSQL validation.

Automated tests cover successful canteen and retail purchases, balanced journal posting, idempotent retries and conflicting reuse, daily/per-transaction limits, insufficient balance, frozen wallets, rejected-attempt isolation, inventory updates, business-unit authorization, and role-scoped rejection visibility.

## Not yet implemented

This foundation is not a completed POS product. There is not yet an administrative UI/workflow to provision BUMM units, assign users, manage products or configure limits; no real-time RFID bridge/device authorization; no receipt printing; no refund/reversal service; no merchant settlement request/payment workflow; no cross-school foundation analytics; and no BUMM dashboard or sales reporting interface. No production deployment should enable the simulator. PostgreSQL has not been available for this session's migration/locking tests.
