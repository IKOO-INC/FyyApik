# Financial Accounting

## Implemented accounting foundation
- Per-school ledger account catalog.
- Journal entry and lines with positive integer debit/credit units, one side per line.
- Relational tenant composite references.
- Top-up approval records a balanced journal: debit school cash, credit student-wallet liability.
- PostgreSQL deferred constraint trigger validates at transaction commit; posted journal entries/lines and posted wallet transactions are immutable, and top-up requests cannot be altered after resolution. Application corrections must use a reversal.

## Accounting treatment
A wallet load is not automatically school revenue. Canteen/other purchases should debit the wallet liability and credit the applicable revenue account; stock cost and inventory accounting remain unimplemented. Opening balances from the JSON demo are not posted as assets/liabilities and must be reconciled before import.

## Remaining
Chart-of-accounts configuration and authorization workflow, payment verification, expenses, cash/bank accounts, reconciliation, budgets, invoices, receipts, taxes, periods/closing, trial balance, statements, audit attachments, reversal workflows and financial reporting. No financial statement is currently generated from this schema.
