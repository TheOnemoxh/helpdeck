# Changelog

## Unreleased

Fixes from an external code review.

### Security
- Login limits count only failed attempts, per (e-mail, IP) and per e-mail, so guessing cannot lock a user out.
- JWTs carry and require an issuer and an audience.
- E-mail verification and password reset with hashed, single-use tokens; a reset revokes all sessions.
- GitHub sign-in: `state` kept in PostgreSQL and bound to the browser; links only to verified addresses.
- Invitations: passwordless accounts must sign in as themselves to accept.
- The webhook SSRF guard runs in every environment, on save and on send; errors no longer echo responses.
- Stripe: stale and unpaid events are ignored.
- Unexpected errors return a JSON 500 with CORS headers and a request id; database errors are logged without SQL.
- CI: least-privilege token, actions pinned by SHA, pip-audit, npm audit, Bandit, Gitleaks, Dependabot.
- Docker: unprivileged nginx with security headers on every route; database ports bound to localhost.

### Added
- Private demo sandboxes per visitor instead of a shared demo account.
- Two-way e-mail: signed `Reply-To` on agent replies and a signed inbound webhook.
- Account page: profile, password, leave workspace, delete account. Owners can delete a workspace.
- Webhooks: edit, pause, rotate the secret, redeliver.
- Prometheus business metrics; 404 and error pages; cross-tab token refresh.

### Fixed
- Plan limits and ownership changes are race-free (row lock on the workspace).
- SLA due dates follow priority and policy changes; removed members lose their tickets.
- The cron only visits workspaces with work to do; the average reply time covers the last 30 days.
- Database conflicts return 409 instead of 500.

## 0.1.0 (2026-12-17)

First public demo on Vercel and Supabase.
