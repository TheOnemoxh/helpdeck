# Helpdeck

[![CI](https://github.com/TheOnemoxh/helpdeck/actions/workflows/ci.yml/badge.svg)](https://github.com/TheOnemoxh/helpdeck/actions/workflows/ci.yml)
![Python 3.13](https://img.shields.io/badge/python-3.13-3776ab)
![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-336791)
![React 19](https://img.shields.io/badge/React-19-149eca)

**Helpdeck is a multi-tenant customer-support SaaS.** Companies sign up, invite their team, receive tickets from customers and track how quickly each one gets a first reply. Every workspace's data is isolated by PostgreSQL itself, not just by `WHERE` clauses in the code.

**Live demo: [helpdeck-web.vercel.app](https://helpdeck-web.vercel.app)**. Press "Try the live demo" on the sign-in page: you get a **private copy** of the Northwind Outfitters workspace, signed in as its owner, that nobody else sees and that deletes itself after two hours. You can also create your own workspace. The demo sends no real e-mail and switches plans without payment.

![Demo: signing in, triaging the queue and replying to an overdue ticket](docs/demo.gif)

## Highlights

| Area | What it does | How |
| --- | --- | --- |
| **Tenant isolation** | A workspace can never read or write another workspace's rows | PostgreSQL [Row-Level Security](backend/alembic/versions/20261215_0002_row_level_security.py) on every tenant table, a runtime DB role without `BYPASSRLS`, and a transaction-scoped `app.tenant_id` setting. Missing context returns zero rows (fails closed). |
| **Authentication** | Email + password, GitHub sign-in, API keys | OAuth2 password flow with 15-minute JWTs (issuer and audience checked); opaque refresh tokens stored hashed and **rotated on every use with reuse detection**; e-mail verification and password reset with hashed single-use tokens; GitHub OAuth 2.0 with **PKCE** and a `state` bound to the browser; Argon2id hashing; login limits that count only failures, so an attacker cannot lock a user out |
| **Authorization** | Owner, admin, agent and viewer roles | A permission matrix checked per endpoint; membership is re-validated on every request so removing someone revokes access immediately |
| **SLA tracking** | Per-priority first-reply targets | Deadlines computed on create and recomputed when the priority or the policy changes; the first public reply stops the clock; a watchdog flags breaches and emails the assignee |
| **Two-way e-mail** | Customers write in and reply by e-mail | Agent replies are e-mailed with a signed `Reply-To`; a signed inbound webhook turns replies into comments and new mail into tickets |
| **Webhooks** | Tenants subscribe to events (`ticket.created`, `ticket.sla_breached`, ...) | Transactional outbox, HMAC-SHA256 signatures, exponential backoff with 6 attempts, delivery log with manual redelivery, secret rotation, SSRF guard with DNS pinning in every environment |
| **Billing** | Free, Pro and Business plans with enforced limits | Stripe Checkout and Customer Portal in **test mode**; signature-verified, idempotent webhooks; `402 Payment Required` when a plan limit is hit |
| **Audit log** | Who changed what, and when | Written in the same transaction as the change; the app role cannot `UPDATE` or `DELETE` it |
| **Account lifecycle** | Users and owners stay in control of their data | Profile and password changes, leaving a workspace, deleting an account or a whole workspace |
| **Operations** | Production-minded defaults | Structured JSON logs with request and tenant ids, Prometheus `/metrics` with business counters (logins failed, SLA breaches, webhook outcomes), health and readiness probes, security headers, rate limiting on Redis or PostgreSQL |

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
    API -- rate limits, job queue --> R[(Redis)]
    R --> W[Celery worker]
    B[Celery Beat] --> R
    W --> PG
    W -- SMTP --> M[Mailpit / SMTP]
    W -- signed POST --> H[Tenant webhooks]
    In[Inbound e-mail provider] -- signed POST --> API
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
| SLA watchdog and webhook retries | Celery Beat every minute | A Vercel Cron call to `GET /api/v1/internal/cron` (Bearer `CRON_SECRET`, which Vercel sends itself; `HELPDECK_CRON_SECRET` also works). The free plan runs it once a day, so the dashboard also checks overdue tickets when an agent opens it |
| `HELPDECK_EMAIL_BACKEND` | `smtp` | `log` in the public demo |
| `HELPDECK_DEMO_MODE` | `false` | `true`: "Try the live demo" creates a private sandbox per visitor (removed after `HELPDECK_DEMO_SANDBOX_HOURS`), invitation links to demo addresses are shown on screen, and plans switch without a payment |

Step-by-step instructions are in [docs/deploy-vercel-supabase.md](docs/deploy-vercel-supabase.md).

On hosted PostgreSQL, migration `0003` also revokes every privilege of Supabase's `anon` and `authenticated` roles, so the auto-generated Data API cannot reach tenant tables. The API connects as `helpdeck_app`, which has no `BYPASSRLS`, exactly as in local development.

## Tests

| Suite | Command | What it covers |
| --- | --- | --- |
| Backend (126 tests, 95% coverage) | `cd backend && uv run pytest --cov=app` | Runs against real PostgreSQL and Redis: isolation, auth flows, token reuse, RBAC matrix, invitations, plan limits, SLA watchdog, webhook signing and retries, Stripe signatures, idempotency and out-of-order events, e-mail verification and password reset, inbound e-mail, concurrency (plan limits, last owner), serverless mode (inline jobs, cron, Postgres rate limits) |
| Frontend unit (20 tests) | `cd frontend && npm test` | SLA clock logic, the API client's token refresh (single-flight and across tabs), accessible components, error and 404 pages |
| End-to-end | `cd frontend && npx playwright test` | A new workspace triages a ticket from creation to first reply; two workspaces cannot see each other |

CI runs linting (Ruff, oxlint), strict type checking (mypy, TypeScript), all three suites and the Docker builds on every push, plus a security job: `pip-audit`, `npm audit`, Bandit and Gitleaks over the full history. Actions are pinned to commit SHAs and Dependabot keeps dependencies current.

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

## Two-way e-mail (optional)

Set `HELPDECK_INBOUND_EMAIL_DOMAIN` (for example `support.example.com`) and `HELPDECK_INBOUND_EMAIL_SECRET`, and point your provider's inbound webhook (Postmark, SendGrid, Mailgun, or a small adapter) to `POST /api/v1/inbound/email` with JSON `{"from": "...", "to": ["..."], "subject": "...", "text": "..."}` and the header `Helpdeck-Signature: t=<unix time>,v1=<hex HMAC-SHA256 of "t.body">`. Each workspace gets a signed address like `reply+n<code>@support.example.com` (shown under Settings > Inbound e-mail), and replies go back into the right ticket. Without these settings the feature is off.

## Security

See [SECURITY.md](SECURITY.md) for the threat model and the controls that address each threat.

## Author

Built by **Samuel David Molina Romero** ([@TheOnemoxh](https://github.com/TheOnemoxh)), Systems Engineering student in Colombia.

Licensed under the [MIT License](LICENSE).
