# API Documentation — FyyApik

## Existing demo routes

The original Flask pages and `/api/students`, `/api/admin/transactions`, and `/api/user/transactions` routes remain backed by the JSON demo store. They are not a stable public multi-tenant API. Do not treat these routes as connected to the relational records.

## Relational wallet API (incremental)

These endpoints use the relational `users`, school memberships, RBAC grants, student-account links, wallet, top-up and ledger tables. They are separate from the JSON-backed portal pages; enabling them does **not** migrate or rewrite demo records. They return 404 unless `FYYAPIK_RELATIONAL_API_ENABLED=true` is explicitly configured. Keep this flag disabled until schema migration, RBAC seeding, tenant/user provisioning, and operational rate limiting/monitoring are in place; the endpoints are not yet a public production API.

All unsafe requests require a session CSRF token in `X-CSRF-Token` (or form `_csrf_token`). Obtain it from `GET /api/v1/session`. Responses for private routes are not cached.

- `GET /api/v1/session` — returns `authenticated` and a CSRF token. If authenticated, also returns the relational user, full name and selected school.
- `POST /api/v1/session` — JSON `{ "email": "...", "password": "...", "school_id": "optional-validated-id" }`. The requested school is checked against active memberships; it is never trusted as authorization. Omit `school_id` only when exactly one active school is available. A multi-school user receives a 409 response with their authorized school IDs/names, then must select one.
- `DELETE /api/v1/session` — clears the relational browser session and increments the user's relational session version, revoking other relational sessions (CSRF required).
- `GET /api/v1/wallet` — returns the authenticated user's linked active student wallet and up to 50 posted transactions. `student_id` may select only a student linked to the authenticated user in the server-selected school.
- `POST /api/v1/wallet/topups` — JSON `{ "student_id": "...", "amount_minor": 20000 }`; requires `wallet.topup.request`, the active student's linked account, and an `Idempotency-Key` header. It creates a pending request and does not credit the wallet.
- `GET /api/v1/admin/topups?status=pending` — lists up to 100 requests from the selected school and requires `wallet.read`.
- `POST /api/v1/admin/topups/{request_id}/approve` or `/reject` — requires `wallet.topup.approve`. The service checks the request against the server-selected school; approval updates wallet, posted transaction, and balanced journal in one database transaction, once only.

The API returns ordinary HTTP 4xx responses for authentication, permission, tenant, validation and conflict failures. Monetary values are exact integer minor units (IDR rupiah in the current school currency), never floating point. A rejected or pending request does not alter wallet balance.

## Provisioning and rollout boundary

Apply migrations and run `flask seed-rbac`, then provision active organizations/schools, users, memberships, student records, wallets, ledger accounts, and `student_accounts` links before using these endpoints. The relational API authenticates against relational user emails and password hashes; it does not reuse JSON-demo usernames. No automatic import of `data/db.json` is performed, and no production portal-wide switch is enabled. The legacy pages continue using JSON until a separately planned, backed-up migration and remaining route integration have been verified.

Never accept a client-supplied school ID as authorization. `school_id` is accepted only at login as a requested selection and is checked against active membership before it enters the session. All subsequent data/service queries use the server-side session school.
