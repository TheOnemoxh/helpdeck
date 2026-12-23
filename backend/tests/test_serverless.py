"""The serverless profile used by the Vercel demo: inline jobs, PostgreSQL rate limits,
the cron endpoint and demo-only conveniences."""

import httpx
import pytest
import respx
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import text

from app.core.config import get_settings
from app.services import jobs

HOOK_URL = "https://hooks.example.com/helpdeck"


@pytest.fixture
def serverless(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "job_mode", "inline")
    monkeypatch.setattr(settings, "rate_limit_backend", "postgres")
    monkeypatch.setattr(settings, "email_backend", "log")
    monkeypatch.setattr(settings, "demo_mode", True)
    monkeypatch.setattr(settings, "cron_secret", SecretStr("cron-test-secret"))
    jobs.set_dispatcher(None)  # use the real inline dispatcher
    yield settings


@respx.mock
async def test_webhook_is_delivered_inline_after_commit(
    client: AsyncClient, register, new_ticket, serverless
) -> None:
    owner = await register()
    route = respx.post(HOOK_URL).mock(return_value=httpx.Response(200))
    hook = (
        await client.post(
            "/api/v1/webhooks",
            json={"url": HOOK_URL, "events": ["ticket.created"]},
            headers=owner.headers,
        )
    ).json()
    await new_ticket(owner)
    assert route.call_count == 1
    deliveries = (
        await client.get(f"/api/v1/webhooks/{hook['id']}/deliveries", headers=owner.headers)
    ).json()
    assert deliveries[0]["status"] == "succeeded"


@respx.mock
async def test_failed_inline_delivery_does_not_fail_request_and_cron_retries(
    client: AsyncClient, register, new_ticket, serverless, owner_engine
) -> None:
    owner = await register()
    route = respx.post(HOOK_URL).mock(return_value=httpx.Response(503))
    hook = (
        await client.post(
            "/api/v1/webhooks",
            json={"url": HOOK_URL, "events": ["ticket.created"]},
            headers=owner.headers,
        )
    ).json()
    await new_ticket(owner)  # still 201 although the receiver is down
    async with owner_engine.begin() as conn:
        await conn.execute(text("UPDATE webhook_deliveries SET next_attempt_at = now()"))

    route.mock(return_value=httpx.Response(200))
    res = await client.get(
        "/api/v1/internal/cron", headers={"Authorization": "Bearer cron-test-secret"}
    )
    assert res.json() == {"sla_breached": 0, "webhooks_retried": 1, "demo_sandboxes_removed": 0}
    deliveries = (
        await client.get(f"/api/v1/webhooks/{hook['id']}/deliveries", headers=owner.headers)
    ).json()
    assert deliveries[0]["status"] == "succeeded"
    assert deliveries[0]["attempts"] == 2


async def test_cron_requires_secret(client: AsyncClient, serverless, monkeypatch) -> None:
    assert (await client.get("/api/v1/internal/cron")).status_code == 401
    bad = {"Authorization": "Bearer wrong"}
    assert (await client.get("/api/v1/internal/cron", headers=bad)).status_code == 401
    monkeypatch.setattr(serverless, "cron_secret", SecretStr(""))
    assert (await client.get("/api/v1/internal/cron")).status_code == 404


async def test_dashboard_refresh_flags_overdue_tickets(
    client: AsyncClient, register, new_ticket, serverless, owner_engine
) -> None:
    owner = await register()
    await new_ticket(owner)
    async with owner_engine.begin() as conn:
        await conn.execute(text("UPDATE tickets SET sla_due_at = now() - interval '1 minute'"))
    stats = (await client.get("/api/v1/tickets/stats", headers=owner.headers)).json()
    assert stats["breached_open"] == 1


async def test_postgres_rate_limit(client: AsyncClient, register, serverless) -> None:
    await register()
    statuses = [
        (
            await client.post(
                "/api/v1/auth/login", json={"email": "owner@acme.com", "password": "bad-password"}
            )
        ).status_code
        for _ in range(12)
    ]
    assert 429 in statuses


async def test_demo_returns_invite_link_and_switches_plans(
    client: AsyncClient, register, join, serverless
) -> None:
    owner = await register()
    res = await client.post(
        "/api/v1/invitations",
        json={"email": "new@example.com", "role": "agent"},
        headers=owner.headers,
    )
    assert "/invite?token=" in res.json()["invite_url"]
    # A real person's address never gets its link on screen: the inviter could accept it.
    res = await client.post(
        "/api/v1/invitations",
        json={"email": "someone@gmail.com", "role": "agent"},
        headers=owner.headers,
    )
    assert res.json()["invite_url"] is None

    res = await client.post(
        "/api/v1/billing/demo-plan", json={"plan": "pro"}, headers=owner.headers
    )
    assert res.json()["plan"] == "pro"
    assert res.json()["demo_mode"] is True
    audit = (
        await client.get(
            "/api/v1/audit-events",
            params={"action": "billing.plan_changed"},
            headers=owner.headers,
        )
    ).json()["items"]
    assert audit[0]["data"]["stripe_event"] == "demo"


async def test_demo_plan_switch_needs_demo_mode_and_owner(
    client: AsyncClient, register, join
) -> None:
    owner = await register()
    res = await client.post(
        "/api/v1/billing/demo-plan", json={"plan": "pro"}, headers=owner.headers
    )
    assert res.status_code == 404
    res = await client.post(
        "/api/v1/invitations",
        json={"email": "x@acme.com", "role": "agent"},
        headers=owner.headers,
    )
    assert res.json()["invite_url"] is None
