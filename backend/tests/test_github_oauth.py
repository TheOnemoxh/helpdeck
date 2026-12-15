from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from httpx import AsyncClient
from pydantic import SecretStr

from app.core.config import get_settings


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


async def _authorize(client: AsyncClient) -> dict[str, list[str]]:
    res = await client.get("/api/v1/auth/github/authorize")
    assert res.status_code == 200
    return parse_qs(urlparse(res.json()["url"]).query)


async def test_disabled_without_credentials(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/auth/github/authorize")).status_code == 503


@respx.mock
async def test_new_github_user_gets_workspace(client: AsyncClient, github_enabled) -> None:
    query = await _authorize(client)
    assert query["code_challenge_method"] == ["S256"]
    token_route = _mock_github()
    res = await client.post(
        "/api/v1/auth/github/callback", json={"code": "abc", "state": query["state"][0]}
    )
    assert res.status_code == 200, res.text
    # The PKCE verifier stored for this state was sent to GitHub.
    assert b"code_verifier=" in token_route.calls.last.request.content
    me = (
        await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"}
        )
    ).json()
    assert me["user"]["email"] == "dev@gmail.com"
    assert me["tenant"]["role"] == "owner"

    # State is single use.
    again = await client.post(
        "/api/v1/auth/github/callback", json={"code": "abc", "state": query["state"][0]}
    )
    assert again.status_code == 401


@respx.mock
async def test_github_links_existing_account(client: AsyncClient, register, github_enabled) -> None:
    await register("Acme", "owner@acme.com")
    query = await _authorize(client)
    _mock_github(email="owner@acme.com")
    res = await client.post(
        "/api/v1/auth/github/callback", json={"code": "abc", "state": query["state"][0]}
    )
    me = (
        await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"}
        )
    ).json()
    assert me["tenant"]["name"] == "Acme"
    assert len(me["tenants"]) == 1


async def test_unknown_state_rejected(client: AsyncClient, github_enabled) -> None:
    res = await client.post("/api/v1/auth/github/callback", json={"code": "abc", "state": "forged"})
    assert res.status_code == 401
