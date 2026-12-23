"""Background work: webhook delivery and the SLA watchdog, run against the real database."""

import hashlib
import hmac
import json
import uuid

import httpx
import respx
from httpx import AsyncClient
from sqlalchemy import text

from app.db.session import get_sessionmaker
from app.models.enums import DeliveryStatus
from app.services import jobs, sla, webhook_delivery

HOOK_URL = "https://hooks.example.com/helpdeck"


async def _setup_webhook(client: AsyncClient, owner, events: list[str]) -> dict:
    res = await client.post(
        "/api/v1/webhooks", json={"url": HOOK_URL, "events": events}, headers=owner.headers
    )
    return res.json()


async def _deliver(tenant_id: str, delivery_id: str):
    async with get_sessionmaker()() as session, session.begin(), httpx.AsyncClient() as http:
        return await webhook_delivery.deliver(
            session, uuid.UUID(tenant_id), uuid.UUID(delivery_id), http
        )


@respx.mock
async def test_successful_delivery_is_signed(client, register, new_ticket, job_recorder) -> None:
    owner = await register()
    hook = await _setup_webhook(client, owner, ["ticket.created"])
    await new_ticket(owner)
    tenant_id, delivery_id = job_recorder.named(jobs.DELIVER_WEBHOOK)[0]

    route = respx.post(HOOK_URL).mock(return_value=httpx.Response(204))
    delivery = await _deliver(tenant_id, delivery_id)
    assert delivery.status is DeliveryStatus.SUCCEEDED
    assert delivery.attempts == 1

    request = route.calls.last.request
    assert request.headers["Helpdeck-Event"] == "ticket.created"
    t, v1 = (part.split("=", 1)[1] for part in request.headers["Helpdeck-Signature"].split(","))
    expected = hmac.new(hook["secret"].encode(), f"{t}.".encode() + request.content, hashlib.sha256)
    assert hmac.compare_digest(v1, expected.hexdigest())
    assert json.loads(request.content)["type"] == "ticket.created"

    # Delivering again is a no-op: the outbox row is no longer pending.
    again = await _deliver(tenant_id, delivery_id)
    assert again.attempts == 1
    assert route.call_count == 1


@respx.mock
async def test_failed_delivery_backs_off_then_gives_up(
    client, register, new_ticket, job_recorder
) -> None:
    owner = await register()
    await _setup_webhook(client, owner, ["ticket.created"])
    await new_ticket(owner)
    tenant_id, delivery_id = job_recorder.named(jobs.DELIVER_WEBHOOK)[0]
    respx.post(HOOK_URL).mock(return_value=httpx.Response(500))

    first = await _deliver(tenant_id, delivery_id)
    assert first.status is DeliveryStatus.PENDING
    assert first.last_error == "HTTP 500"
    assert first.next_attempt_at is not None
    for _ in range(webhook_delivery.MAX_ATTEMPTS - 1):
        last = await _deliver(tenant_id, delivery_id)
    assert last.status is DeliveryStatus.FAILED
    assert last.attempts == webhook_delivery.MAX_ATTEMPTS


@respx.mock
async def test_network_errors_are_recorded(client, register, new_ticket, job_recorder) -> None:
    owner = await register()
    await _setup_webhook(client, owner, ["ticket.created"])
    await new_ticket(owner)
    tenant_id, delivery_id = job_recorder.named(jobs.DELIVER_WEBHOOK)[0]
    respx.post(HOOK_URL).mock(side_effect=httpx.ConnectError("refused"))
    delivery = await _deliver(tenant_id, delivery_id)
    assert delivery.status is DeliveryStatus.PENDING
    # Generic on purpose: details would turn deliveries into an internal port scanner.
    assert delivery.last_error == "Connection failed"


async def test_ssrf_guard_blocks_private_addresses(monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "environment", "production")
    for url in (
        "http://127.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/",
    ):
        try:
            await webhook_delivery.ensure_public_destination(url)
        except webhook_delivery.BlockedDestination:
            continue
        raise AssertionError(f"{url} should be blocked")


def test_backoff_grows() -> None:
    delays = [webhook_delivery.backoff(n).total_seconds() for n in range(1, 7)]
    assert delays == sorted(delays)
    assert delays[0] == 10


async def test_sla_watchdog_flags_overdue_tickets(
    client, register, join, new_ticket, job_recorder, owner_engine
) -> None:
    owner = await register()
    agent = await join(owner, "agent@acme.com", "agent")
    agent_id = (await client.get("/api/v1/auth/me", headers=agent.headers)).json()["user"]["id"]
    await _setup_webhook(client, owner, ["ticket.sla_breached"])
    overdue = await new_ticket(owner, subject="Overdue", assignee_id=agent_id)
    answered = await new_ticket(owner, subject="Answered")
    await new_ticket(owner, subject="Still in time")
    await client.post(
        f"/api/v1/tickets/{answered['number']}/comments", json={"body": "Hi"}, headers=owner.headers
    )
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE tickets SET sla_due_at = now() - interval '1 minute' "
                "WHERE subject <> 'Still in time'"
            )
        )
    job_recorder.calls.clear()

    assert await sla.check_all(get_sessionmaker()) == 1
    ticket = (
        await client.get(f"/api/v1/tickets/{overdue['number']}", headers=owner.headers)
    ).json()
    assert ticket["sla_breached"] is True
    # The assignee is told, and subscribed webhooks fire.
    assert [args[0] for args in job_recorder.named(jobs.SEND_EMAIL)] == ["agent@acme.com"]
    assert len(job_recorder.named(jobs.DELIVER_WEBHOOK)) == 1
    # Running again does not alert twice.
    assert await sla.check_all(get_sessionmaker()) == 0

    breached = await client.get("/api/v1/tickets", params={"breached": True}, headers=owner.headers)
    assert [t["subject"] for t in breached.json()["items"]] == ["Overdue"]


async def test_webhook_test_ping(client, register, job_recorder) -> None:
    owner = await register()
    hook = await _setup_webhook(client, owner, ["ticket.created"])
    res = await client.post(f"/api/v1/webhooks/{hook['id']}/test", headers=owner.headers)
    assert res.status_code == 202
    assert res.json()["event"] == "ping"
    assert len(job_recorder.named(jobs.DELIVER_WEBHOOK)) == 1


async def test_unknown_webhook_event_rejected(client, register) -> None:
    owner = await register()
    res = await client.post(
        "/api/v1/webhooks",
        json={"url": HOOK_URL, "events": ["ticket.exploded"]},
        headers=owner.headers,
    )
    assert res.status_code == 422
