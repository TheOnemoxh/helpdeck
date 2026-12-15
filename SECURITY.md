# Security model

Helpdeck holds customer conversations for many companies in one database, so the main risk is one tenant seeing another tenant's data. This document lists the threats considered and the control for each.

| Threat | Control | Where |
| --- | --- | --- |
| A bug in a query leaks another tenant's rows | PostgreSQL Row-Level Security on every tenant table, enforced for a runtime role without `BYPASSRLS`; tenant context is transaction-local and fails closed | `alembic/versions/*_row_level_security.py`, `app/db/session.py` |
| A request writes data into another tenant | RLS policies use `WITH CHECK` as well as `USING` | same migration, `tests/test_isolation.py` |
| Stolen refresh token | Refresh tokens are opaque, stored as SHA-256 hashes, single use, and rotated; reusing one revokes the whole token family | `app/services/tokens.py` |
| Long-lived access after removal or demotion | Access tokens last 15 minutes and membership and role are re-read on every request | `app/api/deps.py` |
| Account enumeration on login | Identical response and Argon2 work whether or not the e-mail exists | `app/core/security.py` |
| Password guessing | Argon2id hashes, per-IP login rate limit | `app/api/routes/auth.py` |
| OAuth code interception or CSRF | GitHub flow uses `state` stored server-side for 10 minutes and PKCE (S256) | `app/api/routes/auth.py` |
| Privilege escalation inside a workspace | Admins cannot grant admin or owner; the last owner cannot leave or be demoted; API keys cannot be owners | `app/core/permissions.py`, `app/api/routes/team.py` |
| Leaked API key | Only a hash is stored; keys can be revoked and their last use is shown | `app/models/identity.py` |
| Forged Stripe events | Signature verified with the webhook secret; event ids stored to make processing idempotent | `app/api/routes/billing.py` |
| Server-side request forgery through webhook URLs | In production, destinations resolving to private, loopback or link-local addresses are refused | `app/services/webhook_delivery.py` |
| Tampered audit trail | The application role has no `UPDATE` or `DELETE` on `audit_events` | RLS migration |
| Clickjacking, MIME sniffing | `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, strict CORS allow-list | `app/core/middleware.py`, `frontend/nginx.conf` |

## Known limitations

- Access and refresh tokens are kept in `localStorage` for simplicity. A production deployment should move the refresh token to an `HttpOnly`, `SameSite=Strict` cookie.
- There is no e-mail verification step for password sign-ups yet.
- Rate limits use a fixed window, which allows short bursts at window boundaries.

## Reporting

This is a portfolio project. If you find a problem, please open an issue.
