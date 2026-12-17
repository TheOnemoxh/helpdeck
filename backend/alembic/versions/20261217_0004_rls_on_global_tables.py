"""Row-Level Security on the global tables too, as defence in depth.

Tenant tables already isolate rows per workspace. The global tables (users, tenants, refresh
tokens, Stripe events, rate-limit counters) are read by the API before a tenant is known, so
their policy admits the API role only. Any other role that ever gets a grant on them, such as a
hosted provider's anonymous Data API role, still sees zero rows.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GLOBAL_TABLES = ("users", "tenants", "refresh_tokens", "stripe_events", "rate_limit_counters")


def upgrade() -> None:
    for table in GLOBAL_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY api_role_only ON {table} TO helpdeck_app USING (true) WITH CHECK (true)"
        )
    # Only the schema owner reads the migration bookkeeping.
    op.execute("ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("ALTER TABLE alembic_version DISABLE ROW LEVEL SECURITY")
    for table in GLOBAL_TABLES:
        op.execute(f"DROP POLICY api_role_only ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
