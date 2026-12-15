from httpx import AsyncClient


async def test_health_and_readiness(client: AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).json() == {"status": "ready"}


async def test_security_headers_and_request_id(client: AsyncClient) -> None:
    res = await client.get("/healthz", headers={"X-Request-Id": "abc123"})
    assert res.headers["x-request-id"] == "abc123"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"


async def test_metrics_exposed(client: AsyncClient) -> None:
    await client.get("/healthz")
    body = (await client.get("/metrics")).text
    assert "helpdeck_http_requests_total" in body


async def test_openapi_documents_both_auth_schemes(client: AsyncClient) -> None:
    schema = (await client.get("/openapi.json")).json()
    assert {"HTTPBearer", "APIKeyHeader"} <= set(schema["components"]["securitySchemes"])


async def test_tenant_settings(client: AsyncClient, register) -> None:
    owner = await register()
    res = await client.patch("/api/v1/tenant", json={"name": "Acme Corp"}, headers=owner.headers)
    assert res.json()["name"] == "Acme Corp"
    policies = (await client.get("/api/v1/tenant/sla-policies", headers=owner.headers)).json()
    assert [p["priority"] for p in policies] == ["urgent", "high", "normal", "low"]
    res = await client.put(
        "/api/v1/tenant/sla-policies",
        json=[{"priority": "urgent", "first_response_minutes": 30}],
        headers=owner.headers,
    )
    assert res.json()[0] == {"priority": "urgent", "first_response_minutes": 30}
