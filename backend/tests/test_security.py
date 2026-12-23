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
    monkeypatch.setattr(get_settings(), "login_rate_limit_per_minute", 4)
    await register()
    statuses = [
        (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "OWNER@acme.com", "password": "bad-password"},
                headers={"X-Real-IP": f"203.0.113.{i}"},
            )
        ).status_code
        for i in range(22)
    ]
    # One guess per IP never trips the per-IP limit, but the account-wide one (5x) does.
    assert statuses[:20] == [401] * 20
    assert statuses[20:] == [429, 429]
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
    _fake_dns(monkeypatch, "93.184.216.34")
    monkeypatch.setattr(get_settings(), "webhook_allowed_hosts", [])
    await client.post(
        "/api/v1/webhooks",
        json={"url": "https://hooks.example.com:8443/in", "events": ["ticket.created"]},
        headers=owner.headers,
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "job_mode", "inline")
    jobs.set_dispatcher(None)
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


async def test_failed_logins_cannot_lock_out_the_real_owner(
    client: AsyncClient, register, monkeypatch
) -> None:
    """Only failures count, per (account, IP): someone guessing from elsewhere does not stop
    the owner's correct password."""
    monkeypatch.setattr(get_settings(), "client_ip_header", "x-real-ip")
    owner = await register()
    for _ in range(10):
        await client.post(
            "/api/v1/auth/login",
            json={"email": owner.email, "password": "bad-password"},
            headers={"X-Real-IP": "203.0.113.9"},
        )
    blocked = await client.post(
        "/api/v1/auth/login",
        json={"email": owner.email, "password": owner.password},
        headers={"X-Real-IP": "203.0.113.9"},
    )
    assert blocked.status_code == 429
    mine = await client.post(
        "/api/v1/auth/login",
        json={"email": owner.email, "password": owner.password},
        headers={"X-Real-IP": "192.0.2.50"},
    )
    assert mine.status_code == 200
    # Correct logins are not counted at all.
    for _ in range(12):
        ok = await client.post(
            "/api/v1/auth/login",
            json={"email": owner.email, "password": owner.password},
            headers={"X-Real-IP": f"192.0.2.{60 + _}"},
        )
        assert ok.status_code == 200


async def test_ssrf_guard_applies_outside_production_and_on_save(
    client: AsyncClient, register, monkeypatch
) -> None:
    owner = await register()
    monkeypatch.setattr(get_settings(), "environment", "development")
    for url in ("http://169.254.169.254/latest", "http://127.0.0.1:6379/", "http://10.0.0.5/"):
        res = await client.post(
            "/api/v1/webhooks",
            json={"url": url, "events": ["ticket.created"]},
            headers=owner.headers,
        )
        assert res.status_code == 400, url
        assert res.json()["code"] == "destination_not_allowed"


async def test_unexpected_errors_keep_request_id_and_cors(
    client: AsyncClient, register, monkeypatch
) -> None:
    owner = await register()

    async def boom(*_: object, **__: object) -> None:
        raise RuntimeError("kaboom with secret detail")

    from app.services import tickets as ticket_service

    monkeypatch.setattr(ticket_service, "average_first_response_minutes", boom)
    origin = get_settings().cors_origins[0]
    res = await client.get("/api/v1/tickets/stats", headers={**owner.headers, "Origin": origin})
    assert res.status_code == 500
    assert res.json() == {"detail": "Internal error", "code": "internal_error"}
    assert res.headers["x-request-id"]
    assert res.headers["access-control-allow-origin"] == origin
    assert res.headers["x-content-type-options"] == "nosniff"


async def test_deactivated_account_loses_access_everywhere(
    client: AsyncClient, register, owner_engine
) -> None:
    owner = await register()
    async with owner_engine.begin() as conn:
        await conn.execute(text("UPDATE users SET is_active = false"))
    assert (await client.get("/api/v1/auth/me", headers=owner.headers)).status_code == 401
    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": owner.refresh_token}
    )
    assert refreshed.status_code == 401


async def test_jwt_must_carry_issuer_and_audience(client: AsyncClient, register) -> None:
    owner = await register()
    claims = jwt.decode(owner.access_token, options={"verify_signature": False})
    secret = get_settings().jwt_secret.get_secret_value()
    for drop in ("iss", "aud"):
        token = jwt.encode({k: v for k, v in claims.items() if k != drop}, secret, "HS256")
        res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 401, drop
    foreign = jwt.encode({**claims, "aud": "another-service"}, secret, "HS256")
    res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {foreign}"})
    assert res.status_code == 401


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
