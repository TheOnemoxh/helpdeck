from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from httpx import AsyncClient
from pydantic import SecretStr

from app.core.config import get_settings
from app.services import jobs


@pytest.fixture
def github_enabled(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "github_client_id", "gh-client")
    monkeypatch.setattr(settings, "github_client_secret", SecretStr("gh-secret"))


def _mock_github(email: str = "dev@gmail.com", gh_id: int = 42) -> respx.Route:
    token = respx.post("https://github.com/login/oauth/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "gho_x"})
    )
    respx.get("https://api.github.com/user").mock(
        return_value=httpx.Response(200, json={"id": gh_id, "login": "dev", "name": "Dev Person"})
    )
    respx.get("https://api.github.com/user/emails").mock(
        return_value=httpx.Response(200, json=[{"email": email, "primary": True, "verified": True}])
    )
    return token


async def _authorize(client: AsyncClient) -> tuple[dict[str, list[str]], str]:
    res = await client.get("/api/v1/auth/github/authorize")
    assert res.status_code == 200
    return parse_qs(urlparse(res.json()["url"]).query), res.json()["browser_key"]


async def _callback(client: AsyncClient, state: str, browser_key: str) -> httpx.Response:
    return await client.post(
        "/api/v1/auth/github/callback",
        json={"code": "abc", "state": state, "browser_key": browser_key},
    )


async def test_disabled_without_credentials(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/auth/github/authorize")).status_code == 503


@respx.mock
async def test_new_github_user_gets_workspace(client: AsyncClient, github_enabled) -> None:
    query, key = await _authorize(client)
    assert query["code_challenge_method"] == ["S256"]
    token_route = _mock_github()
    res = await _callback(client, query["state"][0], key)
    assert res.status_code == 200, res.text
    # The PKCE verifier stored for this state was sent to GitHub.
    assert b"code_verifier=" in token_route.calls.last.request.content
    me = (
        await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"}
        )
    ).json()
    assert me["user"]["email"] == "dev@gmail.com"
    assert me["user"]["email_verified"] is True
    assert me["tenant"]["role"] == "owner"

    # State is single use.
    again = await _callback(client, query["state"][0], key)
    assert again.status_code == 401


async def _verify_email(client: AsyncClient, job_recorder) -> None:
    body = job_recorder.named(jobs.SEND_EMAIL)[-1][2]
    token = body.split("token=")[1].split()[0]
    assert (
        await client.post("/api/v1/auth/verify-email", json={"token": token})
    ).status_code == 200


@respx.mock
async def test_github_links_existing_verified_account(
    client: AsyncClient, register, github_enabled, job_recorder
) -> None:
    await register("Acme", "owner@acme.com")
    await _verify_email(client, job_recorder)
    query, key = await _authorize(client)
    _mock_github(email="owner@acme.com")
    res = await _callback(client, query["state"][0], key)
    me = (
        await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"}
        )
    ).json()
    assert me["tenant"]["name"] == "Acme"
    assert len(me["tenants"]) == 1


@respx.mock
async def test_github_does_not_link_to_unconfirmed_address(
    client: AsyncClient, register, github_enabled
) -> None:
    """Account pre-hijacking: an attacker registers the victim's address with a password of
    their own; the victim's later GitHub sign-in must not land in that account."""
    await register("Attacker Inc", "victim@acme.com")
    query, key = await _authorize(client)
    _mock_github(email="victim@acme.com")
    res = await _callback(client, query["state"][0], key)
    assert res.status_code == 409
    assert res.json()["code"] == "email_not_verified"


@respx.mock
async def test_callback_from_another_browser_is_rejected(
    client: AsyncClient, github_enabled
) -> None:
    """Login CSRF: a callback link made from the attacker's own login carries their state,
    but not the key kept in the victim's browser."""
    query, _attacker_key = await _authorize(client)
    _mock_github()
    res = await _callback(client, query["state"][0], "victims-browser-has-a-different-key")
    assert res.status_code == 401


@respx.mock
async def test_github_errors_are_reported_not_crashing(client: AsyncClient, github_enabled) -> None:
    query, key = await _authorize(client)
    respx.post("https://github.com/login/oauth/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "gho_x"})
    )
    respx.get("https://api.github.com/user").mock(
        return_value=httpx.Response(403, json={"message": "API rate limit exceeded"})
    )
    res = await _callback(client, query["state"][0], key)
    assert res.status_code == 502
    assert res.json()["code"] == "upstream_unavailable"


async def test_unknown_state_rejected(client: AsyncClient, github_enabled) -> None:
    res = await _callback(client, "forged", "key")
    assert res.status_code == 401
