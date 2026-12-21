# Tenant Isolation

## Current schema controls
- Organization owns zero or more schools; independent schools may have no organization.
- School memberships and organization memberships are separate and explicitly active/suspended.
- `rbac.resolve_active_school()` accepts a selected school only if that user has an active direct or organization membership. If multiple schools are available and no selection is provided, it raises `TenantSelectionRequired` rather than guessing.
- `rbac.has_permission()` checks active user, active school, membership scope, role grants and user-level grant/deny overrides. Unknown permissions deny access.
- Financial tables use composite foreign keys containing `school_id`; cross-school wallet/student and journal references fail at the database layer.
- Services also check the actor's active school membership and allowed role for top-up operations.

## Not yet wired
Legacy Flask routes still operate on a single demo JSON dataset with demo roles. They do not use these membership helpers or relational models. Tenant isolation must not be claimed for the current portal until authentication, every query/API and all uploads/reports are migrated and cross-tenant tests cover them.

## Required controller pattern
Authenticate -> call `resolve_active_school` -> check `has_permission` -> query by the verified school ID (never a request parameter alone) -> write through a transaction service. Add PostgreSQL RLS only as defense-in-depth after service policy is established; no RLS policy has yet been deployed.
