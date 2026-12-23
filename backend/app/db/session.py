"""Engine, sessions and the tenant context that drives PostgreSQL Row-Level Security.

Every tenant-scoped table has a policy ``tenant_id = current_setting('app.tenant_id')``.
The application connects with a role that does NOT bypass RLS, and we set the setting with
``set_config(..., is_local => true)`` so it lives only for the current transaction. A request
that forgets to set it sees zero rows instead of everyone's rows: the system fails closed.
"""

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def _engine_options() -> dict[str, Any]:
    settings = get_settings()
    if not settings.db_transaction_pooler:
        return {"pool_pre_ping": True}
    # Serverless functions are short-lived: let the external pooler own the connections, and
    # give every prepared statement a unique name because transactions share server sessions.
    return {
        "poolclass": NullPool,
        "connect_args": {
            "statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"__hd_{uuid.uuid4().hex}__",
        },
    }


def get_engine() -> AsyncEngine:
    global _engine, _sessionmaker
    if _engine is None:
        _engine = create_async_engine(get_settings().database_url, **_engine_options())
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    get_engine()
    if _sessionmaker is None:  # pragma: no cover - get_engine always sets it
        raise RuntimeError("Session factory not initialised")
    return _sessionmaker


def make_worker_sessionmaker() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    """Celery tasks run their own event loop, so they get a fresh engine without pooling."""
    options = _engine_options()
    options["poolclass"] = NullPool
    options.pop("pool_pre_ping", None)
    engine = create_async_engine(get_settings().database_url, **options)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def set_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": str(tenant_id)}
    )
    session.info["tenant_id"] = tenant_id


class UnitOfWork:
    """One transaction per request. Side effects (Celery jobs) run only after commit."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self._after_commit: list[Callable[[], Any]] = []

    def after_commit(self, fn: Callable[[], Any]) -> None:
        self._after_commit.append(fn)

    async def run_after_commit(self) -> None:
        # The transaction is already committed: a failing side effect (broker down, SMTP
        # error) is logged and must not turn the request into an error the client retries.
        for fn in self._after_commit:
            try:
                result = fn()
                if isinstance(result, Awaitable):
                    await result
            except Exception:
                structlog.get_logger("jobs").exception("after_commit.failed")
        self._after_commit.clear()


@asynccontextmanager
async def unit_of_work(
    maker: async_sessionmaker[AsyncSession] | None = None,
) -> AsyncIterator[UnitOfWork]:
    maker = maker or get_sessionmaker()
    async with maker() as session:
        uow = UnitOfWork(session)
        async with session.begin():
            yield uow
        await uow.run_after_commit()
