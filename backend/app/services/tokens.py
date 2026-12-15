"""Issuing, rotating and revoking token pairs."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Unauthorized
from app.core.security import create_access_token, new_opaque_token, sha256
from app.db.session import get_sessionmaker
from app.models import RefreshToken
from app.models.enums import Role
from app.schemas.auth import TokenPair


async def issue_pair(
    session: AsyncSession,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    role: Role,
    family_id: uuid.UUID | None = None,
) -> TokenPair:
    settings = get_settings()
    raw = new_opaque_token()
    session.add(
        RefreshToken(
            user_id=user_id,
            tenant_id=tenant_id,
            family_id=family_id or uuid.uuid4(),
            token_hash=sha256(raw),
            expires_at=datetime.now(UTC) + timedelta(days=settings.refresh_token_days),
        )
    )
    return TokenPair(
        access_token=create_access_token(user_id, tenant_id, role.value),
        refresh_token=raw,
        expires_in=settings.access_token_minutes * 60,
    )


async def consume_refresh_token(session: AsyncSession, raw: str) -> RefreshToken:
    """Marks the token used and returns it. Reusing an already-used token means it leaked,
    so the whole family is revoked and the caller must log in again."""
    token_hash = sha256(raw)
    token = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    now = datetime.now(UTC)
    if token is None or token.revoked_at is not None or token.expires_at <= now:
        raise Unauthorized("Invalid refresh token")
    # Atomic compare-and-set: two concurrent refreshes with the same token cannot both win.
    claimed = await session.scalar(
        update(RefreshToken)
        .where(RefreshToken.id == token.id, RefreshToken.used_at.is_(None))
        .values(used_at=now)
        .returning(RefreshToken.id)
    )
    if claimed is None:
        # Revoke in its own transaction so the revocation survives the error response.
        async with get_sessionmaker()() as other, other.begin():
            await revoke_family(other, token.family_id)
        raise Unauthorized("Refresh token reuse detected; session revoked")
    return token


async def revoke_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
