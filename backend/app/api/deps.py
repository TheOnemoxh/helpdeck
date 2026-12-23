"""Request-scoped dependencies: unit of work, authentication, tenant context and RBAC."""

import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

import jwt
import structlog
from fastapi import Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text

from app.core.config import get_settings
from app.core.errors import Forbidden, Unauthorized
from app.core.permissions import ROLE_PERMISSIONS, Permission
from app.core.rate_limit import hit
from app.core.security import decode_access_token, sha256
from app.db.session import UnitOfWork, set_tenant, unit_of_work
from app.models import ApiKey, Membership, User
from app.models.enums import Role

bearer_scheme = HTTPBearer(auto_error=False)
api_key_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)


async def get_uow() -> AsyncIterator[UnitOfWork]:
    async with unit_of_work() as uow:
        yield uow


UoW = Annotated[UnitOfWork, Depends(get_uow)]


@dataclass(frozen=True, slots=True)
class Principal:
    tenant_id: uuid.UUID
    role: Role
    user_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None

    @property
    def permissions(self) -> frozenset[Permission]:
        return ROLE_PERMISSIONS[self.role]

    def can(self, permission: Permission) -> bool:
        return permission in self.permissions


async def get_principal(
    request: Request,
    uow: UoW,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    api_key: Annotated[str | None, Depends(api_key_scheme)],
) -> Principal:
    session = uow.session
    principal: Principal
    if bearer is not None:
        try:
            claims = decode_access_token(bearer.credentials)
        except jwt.PyJWTError as exc:
            raise Unauthorized("Invalid or expired access token") from exc
        await set_tenant(session, claims.tenant_id)
        # Re-check membership on every request: removing a member revokes access immediately,
        # and a role change takes effect without waiting for the token to expire.
        # A deactivated account loses access at once, like a removed member.
        role = await session.scalar(
            select(Membership.role)
            .join(User, User.id == Membership.user_id)
            .where(Membership.user_id == claims.user_id, User.is_active.is_(True))
        )
        if role is None:
            raise Unauthorized("Membership no longer exists")
        principal = Principal(tenant_id=claims.tenant_id, role=role, user_id=claims.user_id)
    elif api_key is not None:
        key_hash = sha256(api_key)
        tenant_id = await session.scalar(text("SELECT api_key_tenant(:h)"), {"h": key_hash})
        if tenant_id is None:
            raise Unauthorized("Invalid API key")
        await set_tenant(session, tenant_id)
        key = await session.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))
        if key is None:  # revoked between the two queries
            raise Unauthorized("Invalid API key")
        key.last_used_at = datetime.now(UTC)
        principal = Principal(tenant_id=tenant_id, role=key.role, api_key_id=key.id)
    else:
        raise Unauthorized("Not authenticated")

    structlog.contextvars.bind_contextvars(tenant_id=str(principal.tenant_id))
    await hit(f"tenant:{principal.tenant_id}", get_settings().rate_limit_per_minute)
    request.state.principal = principal
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require(
    permission: Permission,
) -> Callable[[Principal], Coroutine[Any, Any, Principal]]:
    async def checker(principal: CurrentPrincipal) -> Principal:
        if not principal.can(permission):
            raise Forbidden(f"Missing permission: {permission.value}")
        return principal

    return checker


def require_user(principal: CurrentPrincipal) -> uuid.UUID:
    if principal.user_id is None:
        raise Forbidden("This endpoint requires a user session, not an API key")
    return principal.user_id


def client_ip(request: Request) -> str | None:
    """The caller's IP: from the trusted proxy header when one is configured, else the peer."""
    header = get_settings().client_ip_header
    if header:
        value = request.headers.get(header, "").split(",")[0].strip()
        if value:
            return value[:64]
    return request.client.host if request.client else None
