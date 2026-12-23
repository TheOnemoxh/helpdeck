# Security model

Helpdeck holds customer conversations for many companies in one database, so the main risk is one tenant seeing another tenant's data. This document lists the threats considered and the control for each.

| Threat | Control | Where |
| --- | --- | --- |
| A bug in a query leaks another tenant's rows | PostgreSQL Row-Level Security on every tenant table, enforced for a runtime role without `BYPASSRLS`; tenant context is transaction-local and fails closed | `alembic/versions/*_row_level_security.py`, `app/db/session.py` |
| A request writes data into another tenant | RLS policies use `WITH CHECK` as well as `USING` | same migration, `tests/test_isolation.py` |
| Stolen refresh token | Refresh tokens are opaque, stored as SHA-256 hashes, single use, and rotated; reusing one revokes the whole token family | `app/services/tokens.py` |
| Long-lived access after removal or demotion | Access tokens last 15 minutes and membership and role are re-read on every request | `app/api/deps.py` |
| Account enumeration on login | Identical response and Argon2 work whether or not the e-mail exists | `app/core/security.py` |
| Password guessing and spraying | Argon2id hashes; limits per (e-mail, IP) and per e-mail that count only **failed** attempts, so a correct password always works and nobody can lock a user out by guessing | `app/api/routes/auth.py`, `app/core/rate_limit.py` |
| Token confusion between services | Access tokens carry and require `iss=helpdeck` and `aud=helpdeck-api` | `app/core/security.py` |
| Account takeover through an unverified address | E-mail verification and password reset use hashed, single-use, short-lived tokens; a reset revokes every session; GitHub sign-in links only to verified addresses; passwordless invitees must sign in as themselves to accept | `app/services/accounts.py`, `app/api/routes/team.py` |
| OAuth code interception or login CSRF | GitHub flow uses PKCE (S256) and a `state` stored server-side for 10 minutes, consumed once and bound to the browser that started the flow | `app/api/routes/auth.py` |
| Races on plan limits and ownership | Quota checks and owner changes lock the workspace row (`FOR UPDATE`), so two parallel requests cannot both pass | `app/services/tenants.py` |
| Privilege escalation inside a workspace | Admins cannot grant admin or owner; the last owner cannot leave or be demoted; API keys cannot be owners | `app/core/permissions.py`, `app/api/routes/team.py` |
| Leaked API key | Only a hash is stored; keys can be revoked and their last use is shown | `app/models/identity.py` |
| Forged or replayed Stripe events | Signature verified with the webhook secret; event ids stored to make processing idempotent; events older than the last one applied are ignored; unpaid checkouts do not upgrade | `app/api/routes/billing.py` |
| Forged inbound e-mail | The inbound webhook needs an HMAC signature less than 5 minutes old; reply addresses are signed per ticket; replies are accepted only from the ticket's requester | `app/api/routes/inbound.py`, `app/services/mail_channel.py` |
| Server-side request forgery through webhook URLs | In every environment, destinations resolving to private, loopback or link-local addresses are refused when saved and again when sent, and the connection is pinned to the checked IP (no DNS rebinding); errors never echo the response | `app/services/webhook_delivery.py` |
| Leaking internals in errors | Unexpected errors return a generic JSON 500 with a request id (CORS headers kept); logs record the exception type, not the SQL or its parameters | `app/core/middleware.py` |
| Tampered audit trail | The application role has no `UPDATE` or `DELETE` on `audit_events` | RLS migration |
| Clickjacking, MIME sniffing | `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, strict CORS allow-list | `app/core/middleware.py`, `frontend/nginx.conf` |

## Public demo

- Each visitor gets a private sandbox workspace with a random owner account that has no password; it is deleted after two hours. Nobody shares an account, so one visitor cannot vandalise what another sees.
- Sandbox creation is rate limited per IP and globally. Demo e-mail is never sent (it is logged, with addresses masked).
- Invitation links are shown on screen only for reserved demo domains (`example.com`, `northwind-demo.com`), never for real addresses.

## Known limitations

- Access and refresh tokens are kept in `localStorage`. Moving the refresh token to an `HttpOnly` cookie needs the SPA and the API on the same site; on `*.vercel.app` they are different sites (it is on the public suffix list), so this would need a same-origin proxy. The strict CSP (`script-src 'self'`) reduces the XSS risk in the meantime.
- Registration answers "already registered" for a taken e-mail, which reveals that an account exists. This is a deliberate usability trade-off; login and password reset do not reveal it.
- Rate limits use a fixed window, which allows short bursts at window boundaries.
- Data is encrypted at rest by the database provider, not by the application.
- There is no multi-factor authentication.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting (**Security > Report a vulnerability** on the repository) and include steps to reproduce. You will get an answer within a week.
