# Helpdeck

[![CI](https://github.com/TheOnemoxh/helpdeck/actions/workflows/ci.yml/badge.svg)](https://github.com/TheOnemoxh/helpdeck/actions/workflows/ci.yml)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776ab)
![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791)
![React 19](https://img.shields.io/badge/React-19-149eca)

**Helpdeck is a multi-tenant customer-support SaaS.** Companies sign up, invite their team, receive tickets from customers and track how quickly each one gets a first reply. Every workspace's data is isolated by PostgreSQL itself, not just by `WHERE` clauses in the code.

**Live demo: [helpdeck-web.vercel.app](https://helpdeck-web.vercel.app)**. Use "Fill in the demo account" on the sign-in page to enter the Northwind Outfitters workspace as its owner, or create your own workspace. The demo resets every day, sends no real e-mail and switches plans without payment.

![Demo: signing in, triaging the queue and replying to an overdue ticket](docs/demo.gif)

## Highlights

| Area | What it does | How |
| --- | --- | --- |
| **Tenant isolation** | A workspace can never read or write another workspace's rows | PostgreSQL [Row-Level Security](backend/alembic/versions/20261215_0002_row_level_security.py) on every tenant table, a runtime DB role without `BYPASSRLS`, and a transaction-scoped `app.tenant_id` setting. Missing context returns zero rows (fails closed). |
| **Authentication** | Email + password, GitHub sign-in, API keys | OAuth2 password flow with 15-minute JWTs; opaque refresh tokens stored hashed and **rotated on every use with reuse detection**; GitHub OAuth 2.0 authorization code flow with **PKCE**; Argon2id hashing; constant-time login to prevent user enumeration |
| **Authorization** | Owner, admin, agent and viewer roles | A permission matrix checked per endpoint; membership is re-validated on every request so removing someone revokes access immediately |
| **SLA tracking** | Per-priority first-reply targets | Deadlines computed on create, the first public reply stops the clock, and a Celery Beat watchdog flags breaches and emails the assignee |
| **Webhooks** | Tenants subscribe to events (`ticket.created`, `ticket.sla_breached`, ...) | Transactional outbox, HMAC-SHA256 signatures, exponential backoff with 6 attempts, delivery log, SSRF guard against private IPs |
| **Billing** | Free, Pro and Business plans with enforced limits | Stripe Checkout and Customer Portal in **test mode**; signature-verified, idempotent webhooks; `402 Payment Required` when a plan limit is hit |
| **Audit log** | Who changed what, and when | Written in the same transaction as the change; the app role cannot `UPDATE` or `DELETE` it |
| **Operations** | Production-minded defaults | Structured JSON logs with request and tenant ids, Prometheus `/metrics`, health and readiness probes, security headers, Redis rate limiting |

## Screenshots

| Queue overview | Ticket list |
| --- | --- |
| ![Overview](docs/screenshots/overview.png) | ![Tickets](docs/screenshots/tickets.png) |
| **Ticket detail** | **Integrations** |
| ![Ticket](docs/screenshots/ticket.png) | ![Settings](docs/screenshots/settings.png) |

## Architecture

```mermaid
flowchart LR
    SPA[React SPA] -- REST + JWT --> API[FastAPI]
    Ext[Integrations] -- X-API-Key --> API
    API -- tenant-scoped transactions --> PG[(PostgreSQL 16<br/>Row-Level Security)]
    API -- rate limits, OAuth state, job queue --> R[(Redis)]
    R --> W[Celery worker]
    B[Celery Beat] --> R
    W --> PG
    W -- SMTP --> M[Mailpit / SMTP]
    W -- signed POST --> H[Tenant webhooks]
    Stripe -- signed webhooks --> API
    API -- Checkout / Portal --> Stripe
    API -- OAuth + PKCE --> GH[GitHub]
```

### How a request is isolated

1. The auth dependency decodes the JWT (or hashes the API key and resolves its tenant through a narrow `SECURITY DEFINER` function).
2. It runs `SELECT set_config('app.tenant_id', :tenant, true)` inside the request's transaction.
3. Every tenant table has the policy `tenant_id = current_setting('app.tenant_id')::uuid` for reads **and** writes (`WITH CHECK`).
4. The setting disappears when the transaction ends, so a pooled connection never carries one tenant's context into another request.

The [isolation tests](backend/tests/test_isolation.py) prove this at the database level: they connect as the runtime role and show that another tenant's rows are invisible, that inserting into another tenant fails, and that no context means no rows.

### Side effects only after commit

E-mails and webhook jobs are registered on the unit of work and dispatched **after** the transaction commits, so a rolled-back request never sends an e-mail. Webhook deliveries are rows in an outbox table written in the same transaction as the change; a periodic task re-enqueues any delivery whose job was lost.

More detail in the [architecture decision records](docs/adr).

## Running it locally

Requirements: Docker with Compose.

```bash
git clone https://github.com/TheOnemoxh/helpdeck.git
cd helpdeck
cp .env.example .env          # optional: Stripe test keys and a GitHub OAuth app
docker compose up --build
docker compose exec api python -m app.scripts.seed
```

| Service | URL |
| --- | --- |
| Web app | http://localhost:5173 (sign in as `demo@northwind-demo.com` / `helpdeck-demo-2026`) |
| API docs (OpenAPI) | http://localhost:8000/docs |
| Mailpit (sent e-mails) | http://localhost:8025 |
| Metrics | http://localhost:8000/metrics |

Billing and GitHub sign-in are optional. Without Stripe keys the billing page explains that payments are not configured, and every other feature works.

### Using the API

```bash
# Create a ticket from another system with an API key (Settings > API keys)
curl -X POST http://localhost:8000/api/v1/tickets \
  -H "X-API-Key: hd_xxxxxxxx_..." -H "Content-Type: application/json" \
  -d '{"subject": "Order arrived damaged", "requester_email": "customer@example.com", "priority": "high"}'
```

### Verifying a webhook

```python
import hashlib, hmac

def verify(secret: str, body: bytes, header: str) -> bool:
    parts = dict(item.split("=", 1) for item in header.split(","))
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + body, hashlib.sha256)
    return hmac.compare_digest(expected.hexdigest(), parts["v1"])
```

## Serverless deployment profile

The same code runs on a long-lived stack (Docker Compose: API, Celery worker, Beat, Redis) or on serverless functions with only PostgreSQL. Switching is configuration, not a fork:

| Setting | Containers | Serverless (Vercel + Supabase) |
| --- | --- | --- |
| `HELPDECK_JOB_MODE` | `celery`: emails and webhooks go to a worker | `inline`: run after the transaction commits, inside the request; failures never fail the request |
| `HELPDECK_RATE_LIMIT_BACKEND` | `redis` | `postgres`: fixed-window counters in `rate_limit_counters` |
| `HELPDECK_DB_TRANSACTION_POOLER` | `false`: pooled connections | `true`: no client pool, no prepared-statement cache (safe behind Supavisor/PgBouncer) |
| SLA watchdog and webhook retries | Celery Beat every minute | A Vercel Cron call to `GET /api/v1/internal/cron` (Bearer `HELPDECK_CRON_SECRET`), plus an on-read check when the dashboard loads |
| `HELPDECK_EMAIL_BACKEND` | `smtp` | `log` in the public demo |
| `HELPDECK_DEMO_MODE` | `false` | `true`: invitation links are shown on screen and plans switch without a payment |

On hosted PostgreSQL, migration `0003` also revokes every privilege of Supabase's `anon` and `authenticated` roles, so the auto-generated Data API cannot reach tenant tables. The API connects as `helpdeck_app`, which has no `BYPASSRLS`, exactly as in local development.

## Tests

| Suite | Command | What it covers |
| --- | --- | --- |
| Backend (87 tests, 93% coverage) | `cd backend && uv run pytest --cov=app` | Runs against real PostgreSQL and Redis: isolation, auth flows, token reuse, RBAC matrix, invitations, plan limits, SLA watchdog, webhook signing and retries, Stripe signatures and idempotency, serverless mode (inline jobs, cron, Postgres rate limits) |
| Frontend unit | `cd frontend && npm test` | SLA clock logic, the API client's single-flight token refresh, accessible components |
| End-to-end | `cd frontend && npx playwright test` | A new workspace triages a ticket from creation to first reply; two workspaces cannot see each other |

CI runs linting (Ruff, oxlint), strict type checking (mypy, TypeScript), all three suites and the Docker builds on every push.

## Project structure

```
backend/
  app/
    api/routes/      HTTP endpoints (auth, tickets, workspace, webhooks, billing)
    api/deps.py      unit of work, authentication, tenant context, permission checks
    core/            settings, security, RBAC matrix, plans, rate limiting, middleware
    models/          SQLAlchemy 2 models
    services/        business logic with no HTTP or Celery imports
    worker/          Celery app and task wrappers
  alembic/           migrations, including the RLS policies
  tests/
frontend/
  src/pages/         screens
  src/components/    UI kit and the SLA clock
  src/lib/           API client, auth context, formatting
  e2e/               Playwright specs
docs/adr/            architecture decision records
```

## Security

See [SECURITY.md](SECURITY.md) for the threat model and the controls that address each threat.

## Author

Built by **Samuel David Molina Romero** ([@TheOnemoxh](https://github.com/TheOnemoxh)), Systems Engineering student in Colombia.

Licensed under the [MIT License](LICENSE).
