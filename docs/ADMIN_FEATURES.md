# Admin feature parity work — reference screenshots

The screenshot set is used as a **feature checklist**, not just a visual target. The new `/admin/fitur` hub is still a single-school legacy-store workflow; it does not make the older JSON store a production, multi-tenant ledger. It is intentionally labelled as such in the UI. Schema-version-4 initialization adds empty arrays and keeps existing collections/records intact.

## Workflows now available in the current admin app

- **Configuration:** institution code/name, leader, address, academic year, school WhatsApp number (stored only), and a school logo upload. Image upload accepts JPEG/PNG/GIF/WebP signatures with a 5 MB limit. Published slider/gallery images are served only when an active gallery row or the current logo references them.
- **Student directory:** search by name/ID, filter by class/year/status, CSV export with spreadsheet-formula escaping, edit data/class/status, class history, and status-driven student-session revocation. Existing add-student workflow remains separate. Academic module can promote classes and record graduation; report grades shown to a student are restricted to that student's published grades.
- **Academic admin:** academic years/terms, classes/rombel and homeroom name, subjects/curriculum entries, weekly schedules with overlap checks, draft grades and explicit publication, class promotion, graduation, and student-visible published grades.
- **KBM and attendance:** lesson journals; manual attendance, shifts, activity master/sessions, duplicate-day guard, and derived attendance totals. No fingerprint sensor is emulated and no biometrics are accepted.
- **Wallet/teller:** admin deposit/withdrawal, atomic class batch actions with idempotency keys, per-student daily/weekly/per-transaction limits and change audit, visible transaction history, cash session open/close and discrepancy record. Cash session math uses the saved demo wallet transactions only.
- **School finance:** admin SPP/fee issuance, partial payments/instalments, static scholarship/discount and fine snapshots, payment idempotency, duplicate external-reference guard, payment register and printable receipt. This is still legacy JSON and is not a double-entry GL.
- **Cash/bank administration:** cash/bank accounts with a declared opening amount, approved-by-admin expense posting constrained to available account balance, and manual statement-vs-book comparison records. This does not import bank statements, connect to a bank, post fee payments into accounts, or replace bookkeeping review.
- **Savings:** admin deposits/withdrawals operate on the separate student savings projection and append an operator-attributed record.
- **Staff/users:** teacher/employee directory and cashier assignment registry; admins can disable/reactivate student portal accounts (revoking sessions) and reset a student's password. Admin-root accounts cannot be promoted/reconfigured through this page.
- **Library and image slider:** book catalog, available-copy tracking, student checkout/return, photo upload/list/archive and public slideshow for active slider images. Production uploads use Cloudinary when `CLOUDINARY_URL` is configured; local development can use local files. Production uploads fail closed when Cloudinary is not configured. Cloudinary delivery is public, so only upload images intended for public display.
- **BUMM:** a local unit/cashier registry plus links to the existing relational BUMM POS, stock, refund, settlement and report UI. The local registry is not itself connected to relational sales. `/bumm/admin` remains the separate BUMM Client-account administrator.

## Explicitly not represented as working integrations

- RFID has a separate school-scoped card+PIN simulator prototype described in `RFID_INTEGRATION.md`; there is still no physical reader, trusted device registry, cryptographic card challenge/response, anti-replay protocol or hardware validation. UID is not proof of card authenticity.
- Fingerprint attendance remains unavailable until a supported reader, SDK and security protocol are selected and tested.
- WhatsApp number is configuration only; no sending integration is active.
- BUMM unit/cashier registry records are not yet linked to the separate relational `BusinessUnit` IDs, so do not combine their data or present the empty local unit reports as sales data.
- No CPS workflow was inferred from its sidebar label because the supplied screenshot does not explain what that acronym means; no fake CPS page was added.
- Teacher logins/role-scoped access, parent/guardian access, class enrollment histories by school and year, timetable attendance synchronization, report-card PDF, payroll, fee catalog/beasiswa rules, automatic late-fee policy, GL, cash/bank transfers, bank-feed matching, close-books and production tenant isolation remain planned relational work.

The admin suite is for feature development and local/test usage. Do not expose it to production institutions as a substitute for the relational, tenant-scoped finance and academic modules.
