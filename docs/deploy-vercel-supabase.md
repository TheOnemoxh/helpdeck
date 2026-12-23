# Deploying on Vercel and Supabase

This is how the public demo runs: two Vercel projects (API and web app) and one Supabase PostgreSQL database. No Redis and no worker are needed; see "Serverless deployment profile" in the README for what changes.

## 1. Database (Supabase)

1. Create a project and note the **transaction pooler** connection string (port `6543`) under *Connect*. Use the host Supabase shows for your project; it varies by region (`aws-N-<region>.pooler.supabase.com`).
2. Create the runtime role the API connects as. It must not bypass RLS:

   ```sql
   CREATE ROLE helpdeck_app LOGIN PASSWORD '<strong random password>' NOBYPASSRLS;
   ```

3. Run the migrations as the `postgres` user. From a machine that can reach the database:

   ```bash
   cd backend
   HELPDECK_DATABASE_URL='postgresql+asyncpg://postgres.<ref>:<password>@<pooler host>:5432/postgres' \
     uv run alembic upgrade head
   ```

   If you can only run SQL through the dashboard, generate it instead with `uv run alembic upgrade head --sql` (or `0004:0005 --sql` for a single step) and paste it into the SQL editor.

Migration `0003` revokes Supabase's `anon` and `authenticated` roles from every table, so the auto-generated Data API cannot read tenant data.

## 2. API (Vercel project, root directory `backend`)

Environment variables:

| Variable | Value |
| --- | --- |
| `HELPDECK_ENVIRONMENT` | `production` |
| `HELPDECK_DATABASE_URL` | `postgresql+asyncpg://helpdeck_app.<ref>:<password>@<pooler host>:6543/postgres` |
| `HELPDECK_DB_TRANSACTION_POOLER` | `true` |
| `HELPDECK_JOB_MODE` | `inline` |
| `HELPDECK_RATE_LIMIT_BACKEND` | `postgres` |
| `HELPDECK_EMAIL_BACKEND` | `log` (or `smtp` with real SMTP settings) |
| `HELPDECK_JWT_SECRET` | `openssl rand -hex 32` |
| `CRON_SECRET` | `openssl rand -hex 32` (Vercel sends it to the cron route) |
| `HELPDECK_CORS_ORIGINS` | `["https://<web project>.vercel.app"]` |
| `HELPDECK_FRONTEND_URL` | `https://<web project>.vercel.app` |
| `HELPDECK_CLIENT_IP_HEADER` | `x-real-ip` |
| `HELPDECK_DEMO_MODE` | `true` only for a public demo |

`backend/vercel.json` schedules `GET /api/v1/internal/cron`. On the Hobby plan crons run at most once a day, which is why the dashboard also checks overdue tickets when it loads.

## 3. Web app (Vercel project, root directory `frontend`)

| Variable | Value |
| --- | --- |
| `VITE_API_URL` | `https://<api project>.vercel.app` |
| `VITE_DEMO_MODE` | `true` for a public demo |

`frontend/vercel.json` serves the single-page app and sets the CSP and other security headers. If you use another API origin, update `connect-src` there.

## 4. Check it

- `GET https://<api>/readyz` answers `{"status":"ready"}`.
- Register a workspace in the web app, create a ticket and reply to it.
- In Vercel, open *Cron Jobs* on the API project and run the job once; it should answer with counts, not 401.

Both projects redeploy on every push to `main`. Apply new migrations **before** merging code that needs them.
