"""Role-based access control. Permissions are checked per endpoint, roles map to permission sets."""

from enum import StrEnum

from app.models.enums import Role


class Permission(StrEnum):
    TICKET_READ = "ticket:read"
    TICKET_WRITE = "ticket:write"
    TICKET_DELETE = "ticket:delete"
    COMMENT_INTERNAL = "comment:internal"
    MEMBER_READ = "member:read"
    MEMBER_MANAGE = "member:manage"
    SETTINGS_MANAGE = "settings:manage"
    API_KEY_MANAGE = "api_key:manage"
    WEBHOOK_MANAGE = "webhook:manage"
    AUDIT_READ = "audit:read"
    BILLING_MANAGE = "billing:manage"
    TENANT_DELETE = "tenant:delete"


_VIEWER = {Permission.TICKET_READ, Permission.MEMBER_READ}
_AGENT = _VIEWER | {Permission.TICKET_WRITE, Permission.COMMENT_INTERNAL}
_ADMIN = _AGENT | {
    Permission.TICKET_DELETE,
    Permission.MEMBER_MANAGE,
    Permission.SETTINGS_MANAGE,
    Permission.API_KEY_MANAGE,
    Permission.WEBHOOK_MANAGE,
    Permission.AUDIT_READ,
}
_OWNER = _ADMIN | {Permission.BILLING_MANAGE, Permission.TENANT_DELETE}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: frozenset(_VIEWER),
    Role.AGENT: frozenset(_AGENT),
    Role.ADMIN: frozenset(_ADMIN),
    Role.OWNER: frozenset(_OWNER),
}

ROLE_RANK: dict[Role, int] = {Role.VIEWER: 0, Role.AGENT: 1, Role.ADMIN: 2, Role.OWNER: 3}


def has_permission(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]


def can_assign_role(actor: Role, target: Role) -> bool:
    """Admins manage agents and viewers; only owners can grant admin or owner."""
    if actor is Role.OWNER:
        return True
    return ROLE_RANK[actor] > ROLE_RANK[target]
