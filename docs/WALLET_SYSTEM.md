# Wallet System

## Relational service implemented
`wallet_service.py` creates a pending top-up without crediting funds, requires an idempotency key, validates the amount, enforces active school/user membership and checks approver roles. Approval locks the request and wallet rows in PostgreSQL, writes one wallet transaction, updates integer balance, and posts a matching journal (Dr cash / Cr student wallet liability) in one SQLAlchemy transaction. Rejection has no balance or journal effect. Reprocessing a resolved request conflicts.

PostgreSQL migration adds deferred balance checks and prevents editing posted journal entries/lines. SQLite tests use a `before_flush` invariant for balanced, immutable posted journals.

## Not yet integrated or production-tested
The legacy student/admin website still uses the JSON demonstration implementation, not this relational service. Relational wallet consumption and full-sale refunds are implemented for the gated POS flow; BUMM records merchant settlement and browser-printable receipts. A settlement payment is a manual attestation, not an external bank transfer verification. RFID hardware, thermal printing, automated bank reconciliation, production failover, and PostgreSQL concurrency validation remain future work. Daily, weekly, and per-transaction wallet limits are enforced for POS purchases. The balance is a cached projection and needs reconciliation controls before production use.

## Units
Amounts are integer units of the configured currency; for IDR the current policy uses whole rupiah. Never convert to binary floating point.
