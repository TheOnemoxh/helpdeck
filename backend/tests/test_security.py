"""Hardening checks run before the public demo: unsafe production config, forged tokens,
client-IP spoofing, password spraying, SSRF via DNS rebinding, exposed metrics and the
daily demo reset."""

import socket
import time
import uuid

import httpx
import jwt
import pytest
import respx
from httpx import AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import text

from app.core.config import Settings, get_settings
from app.services import jobs, webhook_delivery

STRONG = "x" * 40
PROD_DB = "postgresql+asyncpg://helpdeck_app.ref:s3cret@pooler.example.com:6543/postgres"


def test_production_refuses_default_secrets_and_local_database() -> None:
    with pytest.raises(ValidationError) as exc:
        Settings(
            environment="production",
            jwt_secret=SecretStr("change-me-in-production-please-32b"),
            database_url="postgresql+asyncpg://helpdeck_app:helpdeck_app@localhost:5432/helpdeck",
        )
    message = str(exc.value)
    assert "HELPDECK_JWT_SECRET" in message
    assert "HELPDECK_DATABASE_URL" in message

    with pytest.raises(ValidationError, match="CRON_SECRET"):
        Settings(
            environment="production",
            jwt_secret=SecretStr(STRONG),
            database_url=PROD_DB,
            cron_secret=SecretStr("short"),
        )
    with pytest.raises(ValidationError, match="CORS"):
        Settings(
            environment="production",
            jwt_secret=SecretStr(STRONG),
            database_url=PROD_DB,
            cors_origins=["*"],
        )
    ok = Settings(environment="production", jwt_secret=SecretStr(STRONG), database_url=PROD_DB)
    assert ok.is_production


async def test_forged_and_tampered_tokens_are_rejected(client: AsyncClient, register) -> None:
    owner = await register()
    claims = jwt.decode(owner.access_token, options={"verify_signature": False})

    unsigned = jwt.encode(claims, key=None, algorithm="none")
    wrong_key = jwt.encode(claims, "attacker-guessed-key-0123456789abcdef", algorithm="HS256")
    other_tenant = jwt.encode(
        {**claims, "tid": str(uuid.uuid4())}, "attacker-guessed-key-0123456789abcdef"
    )
    expired = jwt.encode(
        {**claims, "exp": int(time.time()) - 60},
        get_settings().jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    for token in (unsigned, wrong_key, other_tenant, expired, owner.access_token[:-4] + "AAAA"):
        response = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401, token


async def test_signed_claims_are_rechecked_against_memberships(
    client: AsyncClient, register, join
) -> None:
    """Even a validly signed token cannot reach a workspace or role the user does not hold."""
    owner = await register()
    stranger = await register("Globex", "owner@globex.com")
    agent = await join(owner, "agent@acme.com", "agent")
    secret = get_settings().jwt_secret.get_secret_value()
    globex = jwt.decode(stranger.access_token, options={"verify_signature": False})["tid"]
    claims = jwt.decode(agent.access_token, options={"verify_signature": False})

    foreign = jwt.encode({**claims, "tid": globex}, secret, algorithm="HS256")
    response = await client.get("/api/v1/tickets", headers={"Authorization": f"Bearer {foreign}"})
    assert response.status_code in (401, 403)

    elevated = jwt.encode({**claims, "role": "owner"}, secret, algorithm="HS256")
    response = await client.delete(
        "/api/v1/tickets/1", headers={"Authorization": f"Bearer {elevated}"}
    )
    assert response.status_code == 403


async def test_spoofed_forwarding_headers_are_ignored_by_default(
    client: AsyncClient, register
) -> None:
    await register()
    statuses = [
        (
            await client.post(
                "/api/v1/auth/login",
                json={"email": f"nobody{i}@acme.com", "password": "bad-password"},
                headers={"X-Forwarded-For": f"203.0.113.{i}", "X-Real-IP": f"198.51.100.{i}"},
            )
        ).status_code
        for i in range(12)
    ]
    # A fresh fake IP per request must not reset the per-IP limit.
    assert 429 in statuses


async def test_password_spraying_from_many_ips_hits_the_account_limit(
    client: AsyncClient, register, monkeypatch
) -> None:
    monkeypatch.setattr(get_settings(), "client_ip_header", "x-real-ip")
    await register()
    statuses = [
        (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "OWNER@acme.com", "password": "bad-password"},
                headers={"X-Real-IP": f"203.0.113.{i}"},
            )
        ).status_code
        for i in range(12)
    ]
    assert 429 in statuses
    # Other accounts from a new IP are unaffected.
    fine = await client.post(
        "/api/v1/auth/login",
        json={"email": "someone@acme.com", "password": "bad-password"},
        headers={"X-Real-IP": "192.0.2.1"},
    )
    assert fine.status_code == 401


def _fake_dns(monkeypatch, *addresses: str) -> None:
    async def getaddrinfo(host, port, **_):  # type: ignore[no-untyped-def]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 0)) for a in addresses]

    import asyncio

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)


async def test_ssrf_guard_rejects_any_private_answer_and_bad_schemes(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "environment", "production")
    _fake_dns(monkeypatch, "93.184.216.34", "10.0.0.7")  # one public, one internal answer
    with pytest.raises(webhook_delivery.BlockedDestination):
        await webhook_delivery.ensure_public_destination("https://rebind.example.com/hook")
    for ip in ("::ffff:127.0.0.1", "100.64.0.1", "fd00::1", "0.0.0.0"):  # noqa: S104
        _fake_dns(monkeypatch, ip)
        with pytest.raises(webhook_delivery.BlockedDestination):
            await webhook_delivery.ensure_public_destination("https://rebind.example.com/hook")
    with pytest.raises(webhook_delivery.BlockedDestination):
        await webhook_delivery.ensure_public_destination("file:///etc/passwd")


@respx.mock
async def test_webhook_connection_is_pinned_to_the_vetted_address(
    client: AsyncClient, register, new_ticket, monkeypatch
) -> None:
    owner = await register()
    await client.post(
        "/api/v1/webhooks",
        json={"url": "https://hooks.example.com:8443/in", "events": ["ticket.created"]},
        headers=owner.headers,
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "job_mode", "inline")
    jobs.set_dispatcher(None)
    _fake_dns(monkeypatch, "93.184.216.34")
    route = respx.post("https://93.184.216.34:8443/in").mock(return_value=httpx.Response(200))

    await new_ticket(owner)

    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers["Host"] == "hooks.example.com:8443"
    assert request.extensions["sni_hostname"] == "hooks.example.com"


async def test_webhook_url_cannot_carry_credentials(client: AsyncClient, register) -> None:
    owner = await register()
    response = await client.post(
        "/api/v1/webhooks",
        json={"url": "https://user:pass@hooks.example.com/in", "events": ["ticket.created"]},
        headers=owner.headers,
    )
    assert response.status_code == 422


async def test_metrics_hidden_in_production_unless_token(client: AsyncClient, monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "production")
    assert (await client.get("/metrics")).status_code == 404
    monkeypatch.setattr(settings, "metrics_token", SecretStr(STRONG))
    assert (await client.get("/metrics")).status_code == 401
    ok = await client.get("/metrics", headers={"Authorization": f"Bearer {STRONG}"})
    assert ok.status_code == 200


async def test_demo_reset_restores_the_demo_and_spares_other_workspaces(
    client: AsyncClient, register, owner_engine, monkeypatch
) -> None:
    from app.scripts.seed import DEMO_PASSWORD, seed

    settings = get_settings()
    monkeypatch.setattr(settings, "demo_mode", True)
    monkeypatch.setattr(settings, "cron_secret", SecretStr("cron-test-secret"))
    other = await register()
    assert await seed()

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "demo@northwind-demo.com", "password": DEMO_PASSWORD},
    )
    demo = {"Authorization": f"Bearer {login.json()['access_token']}"}
    await client.delete("/api/v1/tickets/1", headers=demo)
    await client.patch("/api/v1/tenant", json={"name": "Vandalised"}, headers=demo)

    response = await client.get(
        "/api/v1/internal/cron", headers={"Authorization": "Bearer cron-test-secret"}
    )
    assert response.json()["demo_reset"] is True

    async with owner_engine.connect() as conn:
        names = (await conn.execute(text("SELECT name FROM tenants ORDER BY name"))).scalars()
        assert list(names) == ["Acme", "Northwind Outfitters"]
        tickets = await conn.scalar(
            text(
                "SELECT count(*) FROM tickets t JOIN tenants n ON n.id = t.tenant_id "
                "WHERE n.slug = 'northwind-outfitters'"
            )
        )
        assert tickets == 22
    assert (await client.get("/api/v1/auth/me", headers=other.headers)).status_code == 200


async def test_malformed_filters_are_rejected_not_crashing(client: AsyncClient, register) -> None:
    owner = await register()
    for params in ({"assignee_id": "1' OR '1'='1"}, {"status": "open' --"}, {"limit": "1;DROP"}):
        response = await client.get("/api/v1/tickets", params=params, headers=owner.headers)
        assert response.status_code == 422, params
    response = await client.get(
        "/api/v1/tickets", params={"assignee_id": "none"}, headers=owner.headers
    )
    assert response.status_code == 200
    for number in ("99999999999999999999", "0", "-1"):
        response = await client.get(f"/api/v1/tickets/{number}", headers=owner.headers)
        assert response.status_code == 422, number
