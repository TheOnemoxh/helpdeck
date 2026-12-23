"""Single-use e-mail links: confirm an address, reset a password."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import new_opaque_token, sha256
from app.db.session import UnitOfWork
from app.models import RefreshToken, User, UserToken
from app.services import email

VERIFY_EMAIL = "verify_email"
RESET_PASSWORD = "reset_password"  # noqa: S105  (a purpose label, not a secret)
TTL = {VERIFY_EMAIL: timedelta(days=2), RESET_PASSWORD: timedelta(minutes=30)}


async def _issue(session: AsyncSession, user_id: uuid.UUID, purpose: str) -> str:
    # One live link per purpose: asking again invalidates the previous one.
    now = datetime.now(UTC)
    await session.execute(
        update(UserToken)
        .where(
            UserToken.user_id == user_id, UserToken.purpose == purpose, UserToken.used_at.is_(None)
        )
        .values(used_at=now)
    )
    raw = new_opaque_token()
    session.add(
        UserToken(
            user_id=user_id, purpose=purpose, token_hash=sha256(raw), expires_at=now + TTL[purpose]
        )
    )
    return raw


async def consume(session: AsyncSession, raw: str, purpose: str) -> User:
    """Marks the link used and returns its user; any invalid, used or expired link fails."""
    now = datetime.now(UTC)
    user_id = await session.scalar(
        update(UserToken)
        .where(
            UserToken.token_hash == sha256(raw),
            UserToken.purpose == purpose,
            UserToken.used_at.is_(None),
            UserToken.expires_at > now,
        )
        .values(used_at=now)
        .returning(UserToken.user_id)
    )
    user = await session.get(User, user_id) if user_id else None
    if user is None or not user.is_active:
        raise AppError("This link is invalid or has expired", code="invalid_link")
    return user


async def send_verification(uow: UnitOfWork, user: User) -> None:
    raw = await _issue(uow.session, user.id, VERIFY_EMAIL)
    link = f"{get_settings().frontend_url}/verify-email?token={raw}"
    email.send_after_commit(
        uow,
        user.email,
        "Confirm your e-mail for Helpdeck",
        f"Hi {user.name},\n\nConfirm this address to finish setting up your account "
        f"(the link is valid for 2 days):\n{link}\n",
    )


async def send_password_reset(uow: UnitOfWork, user: User) -> None:
    raw = await _issue(uow.session, user.id, RESET_PASSWORD)
    link = f"{get_settings().frontend_url}/reset-password?token={raw}"
    email.send_after_commit(
        uow,
        user.email,
        "Reset your Helpdeck password",
        f"Hi {user.name},\n\nSomeone asked to reset the password for this account. If it was "
        f"you, choose a new one within 30 minutes:\n{link}\n\n"
        "If it was not you, ignore this message: your password stays the same.\n",
    )


async def revoke_all_sessions(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


async def user_by_email(session: AsyncSession, address: str) -> User | None:
    return await session.scalar(select(User).where(User.email == address.lower()))
