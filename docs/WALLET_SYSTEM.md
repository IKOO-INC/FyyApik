# Wallet System

## Relational service implemented
`wallet_service.py` creates a pending top-up without crediting funds, requires an idempotency key, validates the amount, enforces active school/user membership and checks approver roles. Approval locks the request and wallet rows in PostgreSQL, writes one wallet transaction, updates integer balance, and posts a matching journal (Dr cash / Cr student wallet liability) in one SQLAlchemy transaction. Rejection has no balance or journal effect. Reprocessing a resolved request conflicts.

PostgreSQL migration adds deferred balance checks and prevents editing posted journal entries/lines. SQLite tests use a `before_flush` invariant for balanced, immutable posted journals.

## Not yet integrated or production-tested
The student/admin website still uses the JSON demonstration implementation, not this relational service. No actual cash receipt, payment gateway or external transfer is verified by the code. Wallet consumption, refunds, settlement/reconciliation, concurrent load testing, RFID, canteen sales and production database failover remain future work. The balance is only a cached projection and a reconciliation job is still required.

## Units
Amounts are integer units of the configured currency; for IDR the current policy uses whole rupiah. Never convert to binary floating point.
