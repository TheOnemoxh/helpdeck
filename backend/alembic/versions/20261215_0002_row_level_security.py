"""Row-Level Security policies, the runtime role's grants and SECURITY DEFINER lookups.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "helpdeck_app"

TENANT_TABLES = (
    "memberships",
    "sla_policies",
    "invitations",
    "api_keys",
    "tickets",
    "comments",
    "webhook_endpoints",
    "webhook_deliveries",
    "audit_events",
)

# current_setting(..., true) returns NULL when unset, so a missing tenant context matches nothing.
TENANT_PREDICATE = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}")
    op.execute(f"REVOKE ALL ON alembic_version FROM {APP_ROLE}")
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE}"
    )
    # Audit trail is append-only for the application.
    op.execute(f"REVOKE UPDATE, DELETE ON audit_events FROM {APP_ROLE}")

    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({TENANT_PREDICATE}) WITH CHECK ({TENANT_PREDICATE})"
        )

    # Public entry points must find a tenant before a tenant context exists. These narrow
    # functions run as the table owner and return only what is needed, never whole rows.
    op.execute(
        """
        CREATE FUNCTION user_memberships(p_user_id uuid)
        RETURNS TABLE (tenant_id uuid, role role)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT m.tenant_id, m.role FROM memberships m
            WHERE m.user_id = p_user_id ORDER BY m.created_at
        $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION invitation_tenant(p_token_hash text)
        RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT i.tenant_id FROM invitations i
            WHERE i.token_hash = p_token_hash AND i.accepted_at IS NULL AND i.expires_at > now()
        $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION api_key_tenant(p_key_hash text)
        RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
            SELECT k.tenant_id FROM api_keys k
            WHERE k.key_hash = p_key_hash AND k.revoked_at IS NULL
        $$;
        """
    )
    for fn in (
        "user_memberships(uuid)",
        "invitation_tenant(text)",
        "api_key_tenant(text)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_ROLE}")


def downgrade() -> None:
    for fn in ("user_memberships(uuid)", "invitation_tenant(text)", "api_key_tenant(text)"):
        op.execute(f"DROP FUNCTION IF EXISTS {fn}")
    for table in TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {APP_ROLE}")
