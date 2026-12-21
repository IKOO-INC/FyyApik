# Authentication and Authorization

## Current demo portal
- Password hashes use Werkzeug scrypt; separate admin and student login endpoints.
- Eight-hour sliding signed Flask session, secure/HttpOnly/SameSite=Lax cookies on Vercel, per-user session-version revocation on logout, active-account check, CSRF on unsafe methods and no-store private responses.
- Regression tests verify logout-cookie replay is rejected and role dashboards are isolated.

## Relational identity foundation
`users`, `school_memberships`, `organization_memberships`, `roles`, `permissions`, and permission grants support multi-school identities. `rbac.py` includes an initial small permission catalogue and fails closed for unknown codes.

## Important boundary and next work
The current portal login is still backed by JSON and has demo credentials. The relational identity tables and RBAC functions have not been connected to login, password reset, school switching or Flask route decorators. Add rate limiting, password recovery, invitation/verification, MFA policy, device/session management and route-by-route authorization before production use. Do not use the demo accounts for real users.
