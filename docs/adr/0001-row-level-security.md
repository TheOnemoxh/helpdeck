# 1. Isolate tenants with PostgreSQL Row-Level Security

## Context

All tenants share one schema. The usual approach is to add `WHERE tenant_id = ?` to every query, which works until someone forgets it once.

## Decision

Enable Row-Level Security on every tenant-scoped table with a policy on `current_setting('app.tenant_id')`. The API connects as `helpdeck_app`, a role that does not own the tables and has no `BYPASSRLS`. Each request sets the tenant with `set_config(..., is_local => true)` inside its transaction.

Three public entry points need a tenant before one is known (accepting an invitation, authenticating an API key, listing a user's workspaces at login). Each uses a small `SECURITY DEFINER` function that returns only the tenant id or role, never whole rows.

## Consequences

- A forgotten filter returns nothing instead of everyone's data, which is easy to notice in tests.
- Background jobs must set the context per tenant. The SLA watchdog runs one short transaction per tenant, which also keeps lock times low.
- Policies add a little planning overhead; indexes on `tenant_id` keep it negligible at this scale.
