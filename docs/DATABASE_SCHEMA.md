# Database Schema and Migration Plan

## Implemented migration baseline
`15bbbcddabdb` creates organizations, schools, relational users, organization/school memberships, permissions, students, explicit student-account links, wallets, top-up requests, wallet transactions, chart-of-account records, journal entries and journal lines. `20261221234000` installs PostgreSQL deferred checks for balanced posted journals and immutability. `e24365c0c13f` adds scoped roles and role-permission links; `683c84b4c74c` constrains membership role keys; `c7b93d3e8669` adds platform role assignments; `e7707135743d` adds explicit user-to-student/guardian account links.

Tenant-owned financial records include `school_id`; wallet/student, wallet/transaction, top-up/student, journal/line and journal/account references use composite tenant keys. Deletion of financial and identity parents is restricted rather than cascaded. Unique constraints cover per-school student numbers, references and idempotency keys. Integer currency units and check constraints prevent negative balances and invalid one-sided journal lines.

## Data migration policy
No production records have been copied. Existing JSON IDs and sample balances require review and explicit mapping. Import must be additive, repeatable, backed up and dry-run first; do not treat sample balances as verified cash. No destructive migration has been run against a Supabase database.

## Local commands
```sh
flask --app app db upgrade
flask --app app db check
flask --app app seed-rbac
```
Configure `DATABASE_URL` for PostgreSQL. The default SQLite DB is only for local schema work; it does not change the legacy portal's JSON store.

## Remaining schema work
Guardian relationships, employee/teacher/class history, academic calendars, enrollment, attendance, grades, product/inventory, invoices, budgets, bank/cash, payroll, documents, RFID devices/cards, event/audit log and subscription tables. Add each with reviewed forward migrations and tenant-scoped constraints.
