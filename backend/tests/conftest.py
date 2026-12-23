import os

os.environ.setdefault("HELPDECK_ENVIRONMENT", "test")
os.environ.setdefault(
    "HELPDECK_DATABASE_URL",
    "postgresql+asyncpg://helpdeck_app:helpdeck_app@localhost:5432/helpdeck_test",
)
os.environ.setdefault(
    "HELPDECK_MIGRATION_DATABASE_URL",
    "postgresql+asyncpg://helpdeck:helpdeck@localhost:5432/helpdeck_test",
)
os.environ.setdefault("HELPDECK_REDIS_URL", "redis://localhost:6379/15")
os.environ.setdefault(
    "HELPDECK_JWT_SECRET", "test-secret-that-is-long-enough-for-hs256"
)  # gitleaks:allow
# Local test receivers skip the SSRF guard (it still covers every other host).
os.environ.setdefault("HELPDECK_WEBHOOK_ALLOWED_HOSTS", '["hooks.example.com"]')

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from alembic import command
from app.core.config import get_settings
from app.core.redis import get_redis
from app.main import app
from app.services import jobs

TABLES = (
    "rate_limit_counters, audit_events, webhook_deliveries, webhook_endpoints, comments, "
    "tickets, api_keys, invitations, refresh_tokens, memberships, sla_policies, users, "
    "tenants, stripe_events, user_tokens, oauth_states"
)


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session")
async def owner_engine() -> AsyncIterator[AsyncEngine]:
    """Connects as the schema owner, which bypasses RLS: used only for setup and assertions."""
    engine = create_async_engine(get_settings().migration_database_url)
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_state(owner_engine: AsyncEngine) -> AsyncIterator[None]:
    async with owner_engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    await get_redis().flushdb()
    yield


@dataclass
class JobRecorder:
    calls: list[tuple[str, tuple[Any, ...]]] = field(default_factory=list)

    def __call__(self, name: str, args: tuple[Any, ...]) -> None:
        self.calls.append((name, args))

    def named(self, name: str) -> list[tuple[Any, ...]]:
        return [args for n, args in self.calls if n == name]


@pytest.fixture(autouse=True)
def job_recorder() -> Iterator[JobRecorder]:
    recorder = JobRecorder()
    jobs.set_dispatcher(recorder)
    yield recorder


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@dataclass
class Account:
    email: str
    password: str
    access_token: str
    refresh_token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}


PASSWORD = "correct horse battery"


@pytest.fixture
def register(client: AsyncClient):  # type: ignore[no-untyped-def]
    async def _register(company: str = "Acme", email: str = "owner@acme.com") -> Account:
        res = await client.post(
            "/api/v1/auth/register",
            json={"company_name": company, "name": "Owner", "email": email, "password": PASSWORD},
        )
        assert res.status_code == 201, res.text
        body = res.json()
        return Account(email, PASSWORD, body["access_token"], body["refresh_token"])

    return _register


@pytest.fixture
def join(client: AsyncClient, job_recorder: JobRecorder):  # type: ignore[no-untyped-def]
    """Invites someone into the inviter's workspace and accepts, returning their account."""

    async def _join(inviter: Account, email: str, role: str) -> Account:
        res = await client.post(
            "/api/v1/invitations", json={"email": email, "role": role}, headers=inviter.headers
        )
        assert res.status_code == 201, res.text
        body = job_recorder.named(jobs.SEND_EMAIL)[-1][2]
        token = body.split("token=")[1].split()[0]
        res = await client.post(
            "/api/v1/invitations/accept",
            json={"token": token, "name": email.split("@")[0], "password": PASSWORD},
        )
        assert res.status_code == 200, res.text
        tokens = res.json()
        return Account(email, PASSWORD, tokens["access_token"], tokens["refresh_token"])

    return _join


@pytest.fixture
def new_ticket(client: AsyncClient):  # type: ignore[no-untyped-def]
    async def _new(account: Account, **overrides: Any) -> dict[str, Any]:
        payload = {
            "subject": "Cannot log in",
            "description": "The login page shows an error",
            "requester_email": "customer@example.com",
            **overrides,
        }
        res = await client.post("/api/v1/tickets", json=payload, headers=account.headers)
        assert res.status_code == 201, res.text
        return res.json()  # type: ignore[no-any-return]

    return _new
