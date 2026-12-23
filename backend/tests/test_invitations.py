from httpx import AsyncClient

from app.services import jobs
from tests.conftest import PASSWORD


async def _invite(
    client: AsyncClient, owner, job_recorder, email: str = "new@acme.com", role: str = "agent"
) -> str:
    res = await client.post(
        "/api/v1/invitations", json={"email": email, "role": role}, headers=owner.headers
    )
    assert res.status_code == 201, res.text
    body = job_recorder.named(jobs.SEND_EMAIL)[-1][2]
    return body.split("token=")[1].split()[0]


async def test_invitation_flow_for_new_user(client: AsyncClient, register, job_recorder) -> None:
    owner = await register()
    token = await _invite(client, owner, job_recorder)
    to, subject, _ = job_recorder.named(jobs.SEND_EMAIL)[-1]
    assert to == "new@acme.com"
    assert "Acme" in subject

    preview = await client.get("/api/v1/invitations/preview", params={"token": token})
    assert preview.json() == {
        "tenant_name": "Acme",
        "email": "new@acme.com",
        "role": "agent",
        "account_exists": False,
        "account_has_password": False,
    }
    res = await client.post(
        "/api/v1/invitations/accept", json={"token": token, "name": "New", "password": PASSWORD}
    )
    assert res.status_code == 200
    members = (await client.get("/api/v1/members", headers=owner.headers)).json()
    assert {m["email"]: m["role"] for m in members} == {
        "owner@acme.com": "owner",
        "new@acme.com": "agent",
    }

    # Tokens are single use.
    again = await client.post(
        "/api/v1/invitations/accept", json={"token": token, "name": "New", "password": PASSWORD}
    )
    assert again.status_code == 404


async def test_existing_user_must_prove_password(
    client: AsyncClient, register, job_recorder
) -> None:
    acme = await register("Acme", "owner@acme.com")
    await register("Globex", "owner@globex.com")
    token = await _invite(client, acme, job_recorder, email="owner@globex.com")
    bad = await client.post(
        "/api/v1/invitations/accept", json={"token": token, "password": "not-the-password"}
    )
    assert bad.status_code == 403
    ok = await client.post(
        "/api/v1/invitations/accept", json={"token": token, "password": PASSWORD}
    )
    assert ok.status_code == 200


async def test_invalid_token(client: AsyncClient) -> None:
    res = await client.get("/api/v1/invitations/preview", params={"token": "garbage"})
    assert res.status_code == 404


async def test_cannot_invite_existing_member(client: AsyncClient, register) -> None:
    owner = await register()
    res = await client.post(
        "/api/v1/invitations",
        json={"email": "owner@acme.com", "role": "agent"},
        headers=owner.headers,
    )
    assert res.status_code == 409


async def test_free_plan_seat_limit(client: AsyncClient, register, job_recorder) -> None:
    owner = await register()
    await _invite(client, owner, job_recorder, "a@acme.com")
    await _invite(client, owner, job_recorder, "b@acme.com")
    # Owner + 2 pending invitations fill the 3 free seats.
    res = await client.post(
        "/api/v1/invitations", json={"email": "c@acme.com", "role": "agent"}, headers=owner.headers
    )
    assert res.status_code == 402
    assert res.json()["code"] == "plan_limit_reached"


async def test_revoke_invitation(client: AsyncClient, register, job_recorder) -> None:
    owner = await register()
    token = await _invite(client, owner, job_recorder)
    invitation_id = (await client.get("/api/v1/invitations", headers=owner.headers)).json()[0]["id"]
    assert (
        await client.delete(f"/api/v1/invitations/{invitation_id}", headers=owner.headers)
    ).status_code == 204
    res = await client.post(
        "/api/v1/invitations/accept", json={"token": token, "name": "X", "password": PASSWORD}
    )
    assert res.status_code == 404


async def test_email_is_sent_only_after_commit(client: AsyncClient, register, job_recorder) -> None:
    owner = await register()
    job_recorder.calls.clear()  # the sign-up confirmation e-mail
    # A rejected invitation (bad role for an agent-level actor is impossible here, so use a
    # conflict) must not leave an e-mail job behind.
    await client.post(
        "/api/v1/invitations",
        json={"email": "owner@acme.com", "role": "agent"},
        headers=owner.headers,
    )
    assert job_recorder.named(jobs.SEND_EMAIL) == []
