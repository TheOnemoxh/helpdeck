from datetime import datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import text

from app.services import jobs


async def test_create_ticket_sets_sla_deadline(client: AsyncClient, register, new_ticket) -> None:
    owner = await register()
    ticket = await new_ticket(owner, priority="urgent")
    created = datetime.fromisoformat(ticket["created_at"])
    due = datetime.fromisoformat(ticket["sla_due_at"])
    assert due - created == timedelta(minutes=60)
    assert ticket["status"] == "open"
    assert ticket["sla_breached"] is False


async def test_changing_priority_recomputes_deadline(
    client: AsyncClient, register, new_ticket
) -> None:
    owner = await register()
    ticket = await new_ticket(owner, priority="low")
    res = await client.patch(
        f"/api/v1/tickets/{ticket['number']}", json={"priority": "high"}, headers=owner.headers
    )
    updated = res.json()
    delta = datetime.fromisoformat(updated["sla_due_at"]) - datetime.fromisoformat(
        updated["created_at"]
    )
    assert delta == timedelta(hours=4)


async def test_status_transitions(client: AsyncClient, register, new_ticket) -> None:
    owner = await register()
    number = (await new_ticket(owner))["number"]
    url = f"/api/v1/tickets/{number}"
    res = await client.patch(url, json={"status": "closed"}, headers=owner.headers)
    assert res.json()["resolved_at"] is not None
    res = await client.patch(url, json={"status": "resolved"}, headers=owner.headers)
    assert res.status_code == 400
    assert res.json()["code"] == "invalid_transition"
    res = await client.patch(url, json={"status": "open"}, headers=owner.headers)
    assert res.status_code == 200
    assert res.json()["resolved_at"] is None


async def test_first_public_reply_stops_sla_clock(
    client: AsyncClient, register, new_ticket
) -> None:
    owner = await register()
    number = (await new_ticket(owner))["number"]
    url = f"/api/v1/tickets/{number}"
    await client.post(
        f"{url}/comments", json={"body": "Looking", "internal": True}, headers=owner.headers
    )
    assert (await client.get(url, headers=owner.headers)).json()["first_response_at"] is None
    await client.post(f"{url}/comments", json={"body": "Hi! Try again now."}, headers=owner.headers)
    ticket = (await client.get(url, headers=owner.headers)).json()
    assert ticket["first_response_at"] is not None
    assert ticket["status"] == "pending"


async def test_internal_notes_hidden_from_viewers(
    client: AsyncClient, register, join, new_ticket
) -> None:
    owner = await register()
    viewer = await join(owner, "viewer@acme.com", "viewer")
    number = (await new_ticket(owner))["number"]
    url = f"/api/v1/tickets/{number}/comments"
    await client.post(url, json={"body": "internal note", "internal": True}, headers=owner.headers)
    await client.post(url, json={"body": "public reply"}, headers=owner.headers)
    assert len((await client.get(url, headers=owner.headers)).json()) == 2
    visible = (await client.get(url, headers=viewer.headers)).json()
    assert [c["body"] for c in visible] == ["public reply"]


async def test_assignee_must_be_agent(client: AsyncClient, register, join, new_ticket) -> None:
    owner = await register()
    viewer = await join(owner, "viewer@acme.com", "viewer")
    agent = await join(owner, "agent@acme.com", "agent")
    viewer_id = (await client.get("/api/v1/auth/me", headers=viewer.headers)).json()["user"]["id"]
    agent_id = (await client.get("/api/v1/auth/me", headers=agent.headers)).json()["user"]["id"]
    number = (await new_ticket(owner))["number"]
    url = f"/api/v1/tickets/{number}"
    assert (
        await client.patch(url, json={"assignee_id": viewer_id}, headers=owner.headers)
    ).status_code == 400
    res = await client.patch(url, json={"assignee_id": agent_id}, headers=owner.headers)
    assert res.json()["assignee_id"] == agent_id
    mine = await client.get(
        "/api/v1/tickets", params={"assignee_id": agent_id}, headers=owner.headers
    )
    assert len(mine.json()["items"]) == 1
    res = await client.patch(url, json={"assignee_id": None}, headers=owner.headers)
    assert res.json()["assignee_id"] is None


async def test_filters_search_and_cursor_pagination(
    client: AsyncClient, register, new_ticket
) -> None:
    owner = await register()
    for i in range(7):
        await new_ticket(owner, subject=f"Printer jam {i}", priority="high" if i % 2 else "low")
    await new_ticket(owner, subject="Billing question", description="Invoice is wrong")

    found = await client.get("/api/v1/tickets", params={"q": "invoice"}, headers=owner.headers)
    assert [t["subject"] for t in found.json()["items"]] == ["Billing question"]
    high = await client.get("/api/v1/tickets", params={"priority": "high"}, headers=owner.headers)
    assert len(high.json()["items"]) == 3

    seen: list[int] = []
    cursor = None
    while True:
        params = {"limit": 3, **({"cursor": cursor} if cursor else {})}
        page = (await client.get("/api/v1/tickets", params=params, headers=owner.headers)).json()
        seen += [t["number"] for t in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == list(range(8, 0, -1))

    bad = await client.get("/api/v1/tickets", params={"cursor": "%%%"}, headers=owner.headers)
    assert bad.status_code == 400


async def test_stats(client: AsyncClient, register, new_ticket) -> None:
    owner = await register()
    await new_ticket(owner, priority="urgent")
    second = await new_ticket(owner)
    await client.patch(
        f"/api/v1/tickets/{second['number']}", json={"status": "resolved"}, headers=owner.headers
    )
    stats = (await client.get("/api/v1/tickets/stats", headers=owner.headers)).json()
    assert stats["open"] == 1
    assert stats["resolved"] == 1
    assert stats["by_priority"]["urgent"] == 1
    assert stats["unassigned_open"] == 1


async def test_delete_ticket_is_audited(client: AsyncClient, register, new_ticket) -> None:
    owner = await register()
    number = (await new_ticket(owner))["number"]
    assert (
        await client.delete(f"/api/v1/tickets/{number}", headers=owner.headers)
    ).status_code == 204
    assert (await client.get(f"/api/v1/tickets/{number}", headers=owner.headers)).status_code == 404
    audit = (await client.get("/api/v1/audit-events", headers=owner.headers)).json()["items"]
    assert [e["action"] for e in audit[:2]] == ["ticket.deleted", "ticket.created"]


async def test_monthly_ticket_quota(
    client: AsyncClient, register, new_ticket, owner_engine
) -> None:
    owner = await register()
    await new_ticket(owner)
    async with owner_engine.begin() as conn:
        # Fill the free plan's 100 tickets for this month directly.
        await conn.execute(
            text(
                "INSERT INTO tickets (id, tenant_id, number, subject, description, requester_email,"
                " status, priority, sla_breached, created_at, updated_at) "
                "SELECT gen_random_uuid(), tenant_id, 1000 + g, 's', '', 'a@b.com', 'open',"
                " 'low', false, now(), now() FROM tickets, generate_series(1, 99) g"
            )
        )
    res = await client.post(
        "/api/v1/tickets",
        json={"subject": "One too many", "requester_email": "a@b.com"},
        headers=owner.headers,
    )
    assert res.status_code == 402


async def test_ticket_events_go_to_subscribed_webhooks(
    client: AsyncClient, register, new_ticket, job_recorder
) -> None:
    owner = await register()
    res = await client.post(
        "/api/v1/webhooks",
        json={"url": "https://hooks.example.com/helpdeck", "events": ["ticket.created"]},
        headers=owner.headers,
    )
    assert res.status_code == 201
    assert res.json()["secret"].startswith("whsec_")
    number = (await new_ticket(owner))["number"]
    await client.patch(
        f"/api/v1/tickets/{number}", json={"priority": "high"}, headers=owner.headers
    )
    # Only the subscribed event produced a delivery job.
    assert len(job_recorder.named(jobs.DELIVER_WEBHOOK)) == 1
    webhook_id = res.json()["id"]
    deliveries = (
        await client.get(f"/api/v1/webhooks/{webhook_id}/deliveries", headers=owner.headers)
    ).json()
    assert [d["event"] for d in deliveries] == ["ticket.created"]
    assert deliveries[0]["payload"]["data"]["number"] == number
