# API Documentation — Current Routes

The present Flask routes are prototype endpoints, not a stable multi-tenant public API. Existing routes include demo student/admin login, admin student search and JSON transaction post, student wallet/bill/profile pages, logout and admin demo top-up verification. Unsafe HTTP methods require the session CSRF token (form `_csrf_token` or `X-CSRF-Token`).

The new SQLAlchemy models/services do not yet have public HTTP endpoints. Before creating a versioned API, require relational authentication, resolve an authorized active school server-side, validate permission per action, add request schemas/rate limits/idempotency and document stable error responses. Never accept a browser-provided `school_id` as authorization.
