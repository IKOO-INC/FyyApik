# Wallet System

## Relational service implemented
`wallet_service.py` creates a pending top-up without crediting funds, requires an idempotency key, validates the amount, enforces active school/user membership and checks approver roles. Approval locks the request and wallet rows in PostgreSQL, writes one wallet transaction, updates integer balance, and posts a matching journal (Dr cash / Cr student wallet liability) in one SQLAlchemy transaction. Rejection has no balance or journal effect. Reprocessing a resolved request conflicts.

PostgreSQL migration adds deferred balance checks and prevents editing posted journal entries/lines. SQLite tests use a `before_flush` invariant for balanced, immutable posted journals.

## Not yet integrated or production-tested
The legacy student/admin website still uses the JSON demonstration implementation, not this relational service. Relational wallet consumption is implemented for the explicitly gated POS simulator, and the BUMM client includes merchant settlement request/review/payment recording; neither establishes a real external transfer or bank reconciliation. Refund/reversal, receipt printing, RFID, production failover, PostgreSQL concurrency validation, and reconciliation jobs remain future work. Weekly wallet limits can be configured but are not yet enforced by POS purchase processing. The balance is a cached projection and needs reconciliation controls before production use.

## Units
Amounts are integer units of the configured currency; for IDR the current policy uses whole rupiah. Never convert to binary floating point.
