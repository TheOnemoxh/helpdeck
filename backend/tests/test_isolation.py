"""Tenant isolation is enforced by PostgreSQL itself, not only by application filters."""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.session import get_sessionmaker, set_tenant


async def _tenant_id(client: AsyncClient, account) -> uuid.UUID:
    me = await client.get("/api/v1/auth/me", headers=account.headers)
    return uuid.UUID(me.json()["tenant"]["id"])


async def test_api_never_returns_other_tenants_tickets(
    client: AsyncClient, register, new_ticket
) -> None:
    acme = await register("Acme", "owner@acme.com")
    globex = await register("Globex", "owner@globex.com")
    ticket = await new_ticket(acme, subject="Acme secret")

    assert (
        await client.get(f"/api/v1/tickets/{ticket['number']}", headers=globex.headers)
    ).status_code == 404
    listing = await client.get("/api/v1/tickets", headers=globex.headers)
    assert listing.json()["items"] == []
    search = await client.get("/api/v1/tickets", params={"q": "secret"}, headers=globex.headers)
    assert search.json()["items"] == []


async def test_ticket_numbers_are_per_tenant(client: AsyncClient, register, new_ticket) -> None:
    acme = await register("Acme", "owner@acme.com")
    globex = await register("Globex", "owner@globex.com")
    assert (await new_ticket(acme))["number"] == 1
    assert (await new_ticket(acme))["number"] == 2
    assert (await new_ticket(globex))["number"] == 1


async def test_database_hides_rows_without_tenant_context(
    client: AsyncClient, register, new_ticket
) -> None:
    acme = await register("Acme", "owner@acme.com")
    await new_ticket(acme)
    async with get_sessionmaker()() as session:
        # The app role connects with no tenant set: RLS returns nothing (fails closed).
        count = await session.scalar(text("SELECT count(*) FROM tickets"))
        assert count == 0


async def test_database_hides_rows_of_other_tenant(
    client: AsyncClient, register, new_ticket
) -> None:
    acme = await register("Acme", "owner@acme.com")
    globex = await register("Globex", "owner@globex.com")
    await new_ticket(acme)
    await new_ticket(acme)
    async with get_sessionmaker()() as session, session.begin():
        await set_tenant(session, await _tenant_id(client, globex))
        assert await session.scalar(text("SELECT count(*) FROM tickets")) == 0
        await set_tenant(session, await _tenant_id(client, acme))
        assert await session.scalar(text("SELECT count(*) FROM tickets")) == 2


async def test_database_rejects_writes_into_another_tenant(client: AsyncClient, register) -> None:
    acme = await register("Acme", "owner@acme.com")
    globex = await register("Globex", "owner@globex.com")
    acme_id, globex_id = await _tenant_id(client, acme), await _tenant_id(client, globex)
    with pytest.raises(DBAPIError, match="row-level security"):
        async with get_sessionmaker()() as session, session.begin():
            await set_tenant(session, globex_id)
            await session.execute(
                text(
                    "INSERT INTO tickets (id, tenant_id, number, subject, description, "
                    "requester_email, status, priority, sla_breached, created_at, updated_at) "
                    "VALUES (:id, :t, 99, 'x', '', 'a@b.com', 'open', 'low', false, now(), now())"
                ),
                {"id": uuid.uuid4(), "t": acme_id},
            )


async def test_tenant_context_does_not_leak_between_transactions(
    client: AsyncClient, register, new_ticket
) -> None:
    acme = await register("Acme", "owner@acme.com")
    await new_ticket(acme)
    async with get_sessionmaker()() as session:
        async with session.begin():
            await set_tenant(session, await _tenant_id(client, acme))
            assert await session.scalar(text("SELECT count(*) FROM tickets")) == 1
        # set_config(..., is_local => true) is scoped to the transaction that just ended.
        async with session.begin():
            assert await session.scalar(text("SELECT count(*) FROM tickets")) == 0
