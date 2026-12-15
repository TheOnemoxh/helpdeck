from httpx import AsyncClient

from tests.conftest import PASSWORD


async def test_register_creates_workspace_and_owner(client: AsyncClient, register) -> None:
    owner = await register()
    res = await client.get("/api/v1/auth/me", headers=owner.headers)
    assert res.status_code == 200
    body = res.json()
    assert body["user"]["email"] == "owner@acme.com"
    assert body["tenant"]["slug"] == "acme"
    assert body["tenant"]["role"] == "owner"
    assert "billing:manage" in body["permissions"]


async def test_register_duplicate_email_conflicts(client: AsyncClient, register) -> None:
    await register()
    res = await client.post(
        "/api/v1/auth/register",
        json={
            "company_name": "Other",
            "name": "X",
            "email": "OWNER@acme.com",
            "password": PASSWORD,
        },
    )
    assert res.status_code == 409


async def test_slug_collision_gets_suffix(client: AsyncClient, register) -> None:
    a = await register("Acme", "a@a.com")
    b = await register("Acme", "b@b.com")
    slug_a = (await client.get("/api/v1/auth/me", headers=a.headers)).json()["tenant"]["slug"]
    slug_b = (await client.get("/api/v1/auth/me", headers=b.headers)).json()["tenant"]["slug"]
    assert slug_a == "acme"
    assert slug_b.startswith("acme-") and slug_b != slug_a


async def test_login_success_and_wrong_password(client: AsyncClient, register) -> None:
    await register()
    ok = await client.post(
        "/api/v1/auth/login", json={"email": "owner@acme.com", "password": PASSWORD}
    )
    assert ok.status_code == 200
    assert ok.json()["token_type"] == "bearer"
    bad = await client.post(
        "/api/v1/auth/login", json={"email": "owner@acme.com", "password": "wrong-password"}
    )
    unknown = await client.post(
        "/api/v1/auth/login", json={"email": "nobody@acme.com", "password": "wrong-password"}
    )
    # Same status and message whether or not the account exists (no user enumeration).
    assert bad.status_code == unknown.status_code == 401
    assert bad.json()["detail"] == unknown.json()["detail"]


async def test_oauth2_password_form_endpoint(client: AsyncClient, register) -> None:
    await register()
    res = await client.post(
        "/api/v1/auth/token", data={"username": "owner@acme.com", "password": PASSWORD}
    )
    assert res.status_code == 200
    assert "access_token" in res.json()


async def test_requests_without_or_with_bad_token_are_rejected(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/tickets")).status_code == 401
    res = await client.get("/api/v1/tickets", headers={"Authorization": "Bearer nope"})
    assert res.status_code == 401
    assert res.headers["www-authenticate"] == "Bearer"


async def test_refresh_rotates_and_detects_reuse(client: AsyncClient, register) -> None:
    owner = await register()
    first = await client.post("/api/v1/auth/refresh", json={"refresh_token": owner.refresh_token})
    assert first.status_code == 200
    rotated = first.json()["refresh_token"]
    assert rotated != owner.refresh_token

    # Replaying the old token is treated as theft: it fails and kills the rotated one too.
    replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": owner.refresh_token})
    assert replay.status_code == 401
    after = await client.post("/api/v1/auth/refresh", json={"refresh_token": rotated})
    assert after.status_code == 401


async def test_logout_revokes_refresh_token(client: AsyncClient, register) -> None:
    owner = await register()
    res = await client.post("/api/v1/auth/logout", json={"refresh_token": owner.refresh_token})
    assert res.status_code == 204
    res = await client.post("/api/v1/auth/refresh", json={"refresh_token": owner.refresh_token})
    assert res.status_code == 401


async def test_switch_between_workspaces(client: AsyncClient, register, join) -> None:
    acme = await register("Acme", "owner@acme.com")
    globex = await register("Globex", "owner@globex.com")
    member = await join(acme, "owner@globex.com", "agent")
    me = (await client.get("/api/v1/auth/me", headers=member.headers)).json()
    assert {t["name"] for t in me["tenants"]} == {"Acme", "Globex"}
    globex_id = next(t["id"] for t in me["tenants"] if t["name"] == "Globex")

    res = await client.post(
        "/api/v1/auth/switch-tenant", json={"tenant_id": globex_id}, headers=member.headers
    )
    assert res.status_code == 200
    switched = {"Authorization": f"Bearer {res.json()['access_token']}"}
    me = (await client.get("/api/v1/auth/me", headers=switched)).json()
    assert me["tenant"]["name"] == "Globex"
    assert me["tenant"]["role"] == "owner"

    # Logging in with a slug picks that workspace.
    res = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@globex.com", "password": PASSWORD, "tenant_slug": "acme"},
    )
    assert res.status_code == 200
    assert globex.email  # keeps fixture referenced


async def test_cannot_switch_to_foreign_workspace(client: AsyncClient, register) -> None:
    acme = await register("Acme", "owner@acme.com")
    globex = await register("Globex", "owner@globex.com")
    globex_id = (await client.get("/api/v1/auth/me", headers=globex.headers)).json()["tenant"]["id"]
    res = await client.post(
        "/api/v1/auth/switch-tenant", json={"tenant_id": globex_id}, headers=acme.headers
    )
    assert res.status_code == 403


async def test_removed_member_loses_access_immediately(client: AsyncClient, register, join) -> None:
    owner = await register()
    agent = await join(owner, "agent@acme.com", "agent")
    assert (await client.get("/api/v1/tickets", headers=agent.headers)).status_code == 200
    agent_id = (await client.get("/api/v1/auth/me", headers=agent.headers)).json()["user"]["id"]
    res = await client.delete(f"/api/v1/members/{agent_id}", headers=owner.headers)
    assert res.status_code == 204
    # The access token is still unexpired, but the membership check rejects it.
    assert (await client.get("/api/v1/tickets", headers=agent.headers)).status_code == 401


async def test_login_is_rate_limited(client: AsyncClient, register) -> None:
    await register()
    statuses = [
        (
            await client.post(
                "/api/v1/auth/login", json={"email": "owner@acme.com", "password": "bad-password"}
            )
        ).status_code
        for _ in range(12)
    ]
    assert statuses.count(429) >= 1
    assert (
        "Retry-After"
        in (
            await client.post(
                "/api/v1/auth/login", json={"email": "owner@acme.com", "password": "bad-password"}
            )
        ).headers
    )
