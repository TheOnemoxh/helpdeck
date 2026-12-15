import itertools

import pytest
from httpx import AsyncClient

from app.core.permissions import ROLE_PERMISSIONS, Permission, can_assign_role, has_permission
from app.models.enums import Role


def test_roles_are_strictly_nested() -> None:
    order = [Role.VIEWER, Role.AGENT, Role.ADMIN, Role.OWNER]
    for lower, higher in itertools.pairwise(order):
        assert ROLE_PERMISSIONS[lower] < ROLE_PERMISSIONS[higher]


@pytest.mark.parametrize(
    ("role", "permission", "expected"),
    [
        (Role.VIEWER, Permission.TICKET_READ, True),
        (Role.VIEWER, Permission.TICKET_WRITE, False),
        (Role.AGENT, Permission.TICKET_WRITE, True),
        (Role.AGENT, Permission.MEMBER_MANAGE, False),
        (Role.ADMIN, Permission.MEMBER_MANAGE, True),
        (Role.ADMIN, Permission.BILLING_MANAGE, False),
        (Role.OWNER, Permission.BILLING_MANAGE, True),
    ],
)
def test_permission_matrix(role: Role, permission: Permission, expected: bool) -> None:
    assert has_permission(role, permission) is expected


def test_admins_cannot_grant_admin_or_owner() -> None:
    assert can_assign_role(Role.ADMIN, Role.AGENT)
    assert not can_assign_role(Role.ADMIN, Role.ADMIN)
    assert not can_assign_role(Role.ADMIN, Role.OWNER)
    assert can_assign_role(Role.OWNER, Role.OWNER)


async def test_viewer_can_read_but_not_write(
    client: AsyncClient, register, join, new_ticket
) -> None:
    owner = await register()
    viewer = await join(owner, "viewer@acme.com", "viewer")
    ticket = await new_ticket(owner)
    assert (
        await client.get(f"/api/v1/tickets/{ticket['number']}", headers=viewer.headers)
    ).status_code == 200
    res = await client.post(
        "/api/v1/tickets",
        json={"subject": "Nope", "requester_email": "a@b.com"},
        headers=viewer.headers,
    )
    assert res.status_code == 403
    assert res.json()["code"] == "forbidden"


async def test_agent_cannot_manage_team_or_delete(
    client: AsyncClient, register, join, new_ticket
) -> None:
    owner = await register()
    agent = await join(owner, "agent@acme.com", "agent")
    ticket = await new_ticket(agent)
    res = await client.post(
        "/api/v1/invitations", json={"email": "x@acme.com", "role": "viewer"}, headers=agent.headers
    )
    assert res.status_code == 403
    assert (
        await client.delete(f"/api/v1/tickets/{ticket['number']}", headers=agent.headers)
    ).status_code == 403
    assert (await client.get("/api/v1/audit-events", headers=agent.headers)).status_code == 403
    assert (
        await client.post("/api/v1/billing/checkout", json={"plan": "pro"}, headers=agent.headers)
    ).status_code == 403


async def test_admin_cannot_promote_to_admin(client: AsyncClient, register, join) -> None:
    owner = await register()
    admin = await join(owner, "admin@acme.com", "admin")
    agent = await join(owner, "agent@acme.com", "agent")
    agent_id = (await client.get("/api/v1/auth/me", headers=agent.headers)).json()["user"]["id"]
    res = await client.patch(
        f"/api/v1/members/{agent_id}", json={"role": "admin"}, headers=admin.headers
    )
    assert res.status_code == 403
    res = await client.patch(
        f"/api/v1/members/{agent_id}", json={"role": "viewer"}, headers=admin.headers
    )
    assert res.status_code == 200
    assert res.json()["role"] == "viewer"
    # Role changes apply on the next request, without a new token.
    res = await client.post(
        "/api/v1/tickets",
        json={"subject": "Now read only", "requester_email": "a@b.com"},
        headers=agent.headers,
    )
    assert res.status_code == 403


async def test_last_owner_cannot_leave_or_be_demoted(client: AsyncClient, register, join) -> None:
    owner = await register()
    owner_id = (await client.get("/api/v1/auth/me", headers=owner.headers)).json()["user"]["id"]
    res = await client.patch(
        f"/api/v1/members/{owner_id}", json={"role": "admin"}, headers=owner.headers
    )
    assert res.status_code == 400
    assert res.json()["code"] == "last_owner"
    assert (
        await client.delete(f"/api/v1/members/{owner_id}", headers=owner.headers)
    ).status_code == 400

    second = await join(owner, "second@acme.com", "owner")
    assert second
    res = await client.patch(
        f"/api/v1/members/{owner_id}", json={"role": "admin"}, headers=owner.headers
    )
    assert res.status_code == 200
