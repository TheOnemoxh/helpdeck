from httpx import AsyncClient


async def test_api_key_lifecycle(client: AsyncClient, register) -> None:
    owner = await register()
    res = await client.post(
        "/api/v1/api-keys", json={"name": "Zapier", "role": "agent"}, headers=owner.headers
    )
    assert res.status_code == 201
    created = res.json()
    key = created["key"]
    assert key.startswith(created["prefix"] + "_")
    listed = (await client.get("/api/v1/api-keys", headers=owner.headers)).json()
    assert "key" not in listed[0]  # the secret is shown once only

    headers = {"X-API-Key": key}
    res = await client.post(
        "/api/v1/tickets",
        json={"subject": "From integration", "requester_email": "a@b.com"},
        headers=headers,
    )
    assert res.status_code == 201
    # API keys act inside their tenant but are not users.
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 403

    audit = (await client.get("/api/v1/audit-events", headers=owner.headers)).json()["items"]
    assert audit[0]["actor_api_key_id"] == created["id"]

    assert (
        await client.delete(f"/api/v1/api-keys/{created['id']}", headers=owner.headers)
    ).status_code == 204
    assert (await client.get("/api/v1/tickets", headers=headers)).status_code == 401


async def test_api_keys_cannot_be_owner_and_respect_plan(client: AsyncClient, register) -> None:
    owner = await register()
    res = await client.post(
        "/api/v1/api-keys", json={"name": "x", "role": "owner"}, headers=owner.headers
    )
    assert res.status_code == 403
    assert (
        await client.post("/api/v1/api-keys", json={"name": "a"}, headers=owner.headers)
    ).status_code == 201
    # The free plan allows one key.
    assert (
        await client.post("/api/v1/api-keys", json={"name": "b"}, headers=owner.headers)
    ).status_code == 402


async def test_unknown_api_key(client: AsyncClient) -> None:
    res = await client.get("/api/v1/tickets", headers={"X-API-Key": "hd_nope_nope"})
    assert res.status_code == 401
