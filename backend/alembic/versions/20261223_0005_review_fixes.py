"""Account flows, OAuth state in PostgreSQL, demo sandboxes, comment authorship, indexes.

- ``user_tokens``: hashed single-use links (verify e-mail, reset password).
- ``oauth_states``: pending GitHub logins, bound to the browser that started them; replaces
  Redis so the serverless profile can offer GitHub login too.
- ``users.email_verified_at``; ``demo_expires_at`` on users and tenants for visitor sandboxes.
- ``tenants.stripe_event_at`` to ignore Stripe events delivered out of order.
- ``comments.author_type`` (agent, integration, requester).
- Indexes for the outbox sweep, the audit log and filtered ticket lists.
- SECURITY DEFINER functions that return only the ids of tenants with due work, so scheduled
  jobs stop opening one transaction per tenant.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "helpdeck_app"
NEW_GLOBAL_TABLES = ("user_tokens", "oauth_states")
FUNCTIONS = ("tenants_with_overdue_tickets()", "tenants_with_due_deliveries(interval)")


def upgrade() -> None:
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True)))
    op.add_column("users", sa.Column("demo_expires_at", sa.DateTime(timezone=True)))
    op.add_column("tenants", sa.Column("stripe_event_at", sa.DateTime(timezone=True)))
    op.add_column("tenants", sa.Column("demo_expires_at", sa.DateTime(timezone=True)))
    op.add_column(
        "comments",
        sa.Column("author_type", sa.String(16), nullable=False, server_default="agent"),
    )
    op.create_index(
        "ix_users_demo_expires_at",
        "users",
        ["demo_expires_at"],
        postgresql_where=sa.text("demo_expires_at IS NOT NULL"),
    )
    op.create_index(
        "ix_tenants_demo_expires_at",
        "tenants",
        ["demo_expires_at"],
        postgresql_where=sa.text("demo_expires_at IS NOT NULL"),
    )

    op.create_table(
        "user_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_user_tokens_user_id_users",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_user_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_user_tokens_token_hash"),
    )
    op.create_index("ix_user_tokens_user_id", "user_tokens", ["user_id"])
    op.create_table(
        "oauth_states",
        sa.Column("state_hash", sa.String(64), nullable=False),
        sa.Column("verifier", sa.String(128), nullable=False),
        sa.Column("browser_key_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("state_hash", name="pk_oauth_states"),
    )
    for table in NEW_GLOBAL_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY api_role_only ON {table} TO {APP_ROLE} USING (true) WITH CHECK (true)"
        )

    op.create_index(
        "ix_webhook_deliveries_due",
        "webhook_deliveries",
        ["next_attempt_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_audit_events_tenant_created_id",
        "audit_events",
        ["tenant_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "ix_tickets_tenant_status_created",
        "tickets",
        ["tenant_id", "status", sa.text("created_at DESC")],
    )

    op.execute(
        """
        CREATE FUNCTION tenants_with_overdue_tickets()
        RETURNS SETOF uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT DISTINCT t.tenant_id FROM tickets t
            WHERE t.first_response_at IS NULL AND t.sla_breached = false
              AND t.sla_due_at < now() AND t.status IN ('open', 'pending')
        $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION tenants_with_due_deliveries(p_grace interval)
        RETURNS SETOF uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT DISTINCT d.tenant_id FROM webhook_deliveries d
            WHERE d.status = 'pending'
              AND ((d.next_attempt_at IS NULL AND d.created_at < now() - interval '5 minutes')
                   OR d.next_attempt_at < now() - p_grace)
        $$;
        """
    )
    for fn in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}")


def downgrade() -> None:
    for fn in FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
    op.drop_index("ix_tickets_tenant_status_created", table_name="tickets")
    op.drop_index("ix_audit_events_tenant_created_id", table_name="audit_events")
    op.drop_index("ix_webhook_deliveries_due", table_name="webhook_deliveries")
    op.drop_table("oauth_states")
    op.drop_index("ix_user_tokens_user_id", table_name="user_tokens")
    op.drop_table("user_tokens")
    op.drop_index("ix_tenants_demo_expires_at", table_name="tenants")
    op.drop_index("ix_users_demo_expires_at", table_name="users")
    op.drop_column("comments", "author_type")
    op.drop_column("tenants", "demo_expires_at")
    op.drop_column("tenants", "stripe_event_at")
    op.drop_column("users", "demo_expires_at")
    op.drop_column("users", "email_verified_at")
