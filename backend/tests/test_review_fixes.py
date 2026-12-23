"""Regression tests for the findings of the December 2026 technical review.

Each test names the finding it covers (SEC-xx, BUG-xx, FUN-xx...), so the review and the code
can be read side by side.
"""

import asyncio
import hashlib
import hmac
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import respx
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import get_sessionmaker
from app.services import jobs, mail_channel, sla
from tests.conftest import PASSWORD, Account

INBOUND_SECRET = "inbound-secret-for-tests-0123456789abcdef"


def _link_token(job_recorder: Any, marker: str) -> str:
    body = next(
        args[2] for args in reversed(job_recorder.named(jobs.SEND_EMAIL)) if marker in args[2]
    )
    return str(body.split("token=")[1].split()[0])


async def _me(client: AsyncClient, account: Account) -> dict[str, Any]:
    return (await client.get("/api/v1/auth/me", headers=account.headers)).json()  # type: ignore[no-any-return]


# ---------------- SEC-02: former members ----------------


async def test_removed_member_is_unassigned_and_gets_no_sla_alerts(
    client: AsyncClient, register, join, new_ticket, owner_engine, job_recorder
) -> None:
    owner = await register()
    agent = await join(owner, "agent@acme.com", "agent")
    agent_id = (await _me(client, agent))["user"]["id"]
    ticket = await new_ticket(owner, assignee_id=agent_id)
    res = await client.delete(f"/api/v1/members/{agent_id}", headers=owner.headers)
    assert res.status_code == 204
    after = (await client.get(f"/api/v1/tickets/{ticket['number']}", headers=owner.headers)).json()
    assert after["assignee_id"] is None

    # Even if a stale assignment survived, the alert goes to admins, never to the ex-member.
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tickets SET assignee_id = :a, sla_due_at = now() - interval '1 hour'"),
            {"a": agent_id},
        )
    job_recorder.calls.clear()
    assert await sla.check_all(get_sessionmaker()) == 1
    assert [a[0] for a in job_recorder.named(jobs.SEND_EMAIL)] == ["owner@acme.com"]


# ---------------- BUG-01: GitHub-only accounts and invitations ----------------


async def test_account_without_password_accepts_while_signed_in(
    client: AsyncClient, register, owner_engine, job_recorder
) -> None:
    acme = await register("Acme", "owner@acme.com")
    other = await register("Globex", "dev@globex.com")
    async with owner_engine.begin() as conn:  # as if created by GitHub sign-in
        await conn.execute(
            text("UPDATE users SET password_hash = NULL WHERE email = 'dev@globex.com'")
        )
    await client.post("/api/v1/invitations", json={"email": "dev@globex.com"}, headers=acme.headers)
    token = _link_token(job_recorder, "/invite?token=")
    preview = (await client.get("/api/v1/invitations/preview", params={"token": token})).json()
    assert preview["account_has_password"] is False

    anonymous = await client.post("/api/v1/invitations/accept", json={"token": token})
    assert anonymous.status_code == 403
    assert anonymous.json()["code"] == "sign_in_required"
    stranger = await client.post(
        "/api/v1/invitations/accept", json={"token": token}, headers=acme.headers
    )
    assert stranger.status_code == 403
    ok = await client.post(
        "/api/v1/invitations/accept", json={"token": token}, headers=other.headers
    )
    assert ok.status_code == 200, ok.text


# ---------------- BUG-03: concurrent demotions ----------------


async def test_concurrent_demotions_keep_an_owner(client: AsyncClient, register, join) -> None:
    owner = await register()
    second = await join(owner, "second@acme.com", "owner")
    ids = [(await _me(client, a))["user"]["id"] for a in (owner, second)]
    results = await asyncio.gather(
        client.patch(f"/api/v1/members/{ids[1]}", json={"role": "admin"}, headers=owner.headers),
        client.patch(f"/api/v1/members/{ids[0]}", json={"role": "admin"}, headers=second.headers),
    )
    # The tenant lock serialises them: one wins, the other is refused (last owner, or no
    # longer allowed once demoted), and the workspace keeps exactly one owner.
    codes = sorted(r.status_code for r in results)
    assert codes[0] == 200 and codes[1] in (400, 403)
    winner = owner if results[0].status_code == 200 else second
    roles = [
        m["role"] for m in (await client.get("/api/v1/members", headers=winner.headers)).json()
    ]
    assert roles.count("owner") == 1


# ---------------- BUG-04: comment authorship and the SLA clock ----------------


async def _api_key(client: AsyncClient, owner: Account) -> dict[str, str]:
    key = (
        await client.post("/api/v1/api-keys", json={"name": "Widget"}, headers=owner.headers)
    ).json()["key"]
    return {"X-API-Key": key}


async def test_integration_comments_do_not_stop_the_sla_clock(
    client: AsyncClient, register, new_ticket
) -> None:
    owner = await register()
    key = await _api_key(client, owner)
    ticket = await new_ticket(owner)
    number = ticket["number"]
    note = await client.post(
        f"/api/v1/tickets/{number}/comments", json={"body": "Synced from CRM"}, headers=key
    )
    relayed = await client.post(
        f"/api/v1/tickets/{number}/comments",
        json={"body": "Any news?", "from_requester": True},
        headers=key,
    )
    assert note.json()["author_type"] == "integration"
    assert relayed.json()["author_type"] == "requester"
    after = (await client.get(f"/api/v1/tickets/{number}", headers=owner.headers)).json()
    assert after["first_response_at"] is None
    assert after["status"] == "open"
    # Only integrations may speak for the requester.
    forged = await client.post(
        f"/api/v1/tickets/{number}/comments",
        json={"body": "x", "from_requester": True},
        headers=owner.headers,
    )
    assert forged.status_code == 400


# ---------------- BUG-06: Stripe ordering and payment status ----------------


async def test_stripe_events_out_of_order_and_unpaid_checkouts(
    client: AsyncClient, register
) -> None:
    from app.main import app
    from app.services.payments import get_payment_gateway
    from tests.test_billing import FakeGateway, _event, _post_event

    app.dependency_overrides[get_payment_gateway] = FakeGateway
    try:
        owner = await register()
        tenant_id = (await _me(client, owner))["tenant"]["id"]
        unpaid = _event(
            "evt_a",
            "checkout.session.completed",
            {"client_reference_id": tenant_id, "customer": "cus_1", "payment_status": "unpaid"},
        )
        await _post_event(client, unpaid)
        assert (await client.get("/api/v1/billing", headers=owner.headers)).json()["plan"] == "free"
        bad_ref = _event(
            "evt_b", "checkout.session.completed", {"client_reference_id": "not-a-uuid"}
        )
        assert (await _post_event(client, bad_ref)).status_code == 200

        customer = f"cus_{tenant_id[:8]}"  # what FakeGateway.create_customer returns

        async def subscription(event_id: str, plan: str, created: int) -> None:
            obj = {
                "id": "sub_1",
                "customer": customer,
                "status": "active",
                "metadata": {"plan": plan},
            }
            await _post_event(
                client, _event(event_id, "customer.subscription.updated", obj, created)
            )

        now = int(time.time())
        await client.post("/api/v1/billing/checkout", json={"plan": "pro"}, headers=owner.headers)
        await subscription("evt_new", "business", now)
        await subscription("evt_old", "pro", now - 60)  # delivered late
        billing = (await client.get("/api/v1/billing", headers=owner.headers)).json()
        assert billing["plan"] == "business"
    finally:
        app.dependency_overrides.clear()


# ---------------- BUG-07: races become 409, not 500 ----------------


async def test_concurrent_registrations_conflict_cleanly(client: AsyncClient) -> None:
    body = {"company_name": "Race", "name": "R", "email": "race@acme.com", "password": PASSWORD}
    results = await asyncio.gather(
        *(client.post("/api/v1/auth/register", json=body) for _ in range(3))
    )
    codes = sorted(r.status_code for r in results)
    assert codes.count(201) == 1
    assert set(codes) <= {201, 409}


# ---------------- BUG-08 / BUG-09: audit diff and SLA recalculation ----------------


async def test_explicit_null_is_not_an_audited_change(
    client: AsyncClient, register, new_ticket
) -> None:
    owner = await register()
    ticket = await new_ticket(owner)
    res = await client.patch(
        f"/api/v1/tickets/{ticket['number']}", json={"subject": None}, headers=owner.headers
    )
    assert res.json()["subject"] == ticket["subject"]
    audit = (
        await client.get(
            "/api/v1/audit-events", params={"action": "ticket.updated"}, headers=owner.headers
        )
    ).json()["items"]
    assert audit == []


async def test_sla_follows_priority_and_policy_changes(
    client: AsyncClient, register, new_ticket, owner_engine
) -> None:
    owner = await register()
    ticket = await new_ticket(owner, priority="urgent")
    number = ticket["number"]
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tickets SET sla_breached = true, created_at = now() - interval '2 hours'")
        )
    # Lowering the priority moves the deadline into the future: no longer breached.
    res = await client.patch(
        f"/api/v1/tickets/{number}", json={"priority": "low"}, headers=owner.headers
    )
    assert res.json()["sla_breached"] is False

    policies = [{"priority": "low", "first_response_minutes": 60 * 24 * 7}]
    res = await client.put("/api/v1/tenant/sla-policies", json=policies, headers=owner.headers)
    assert res.status_code == 200
    after = (await client.get(f"/api/v1/tickets/{number}", headers=owner.headers)).json()
    due = datetime.fromisoformat(after["sla_due_at"])
    assert due - datetime.fromisoformat(after["created_at"]) == timedelta(days=7)

    dup = [policies[0], policies[0]]
    res = await client.put("/api/v1/tenant/sla-policies", json=dup, headers=owner.headers)
    assert res.status_code == 400


# ---------------- FUN-02 / SEC-01: account flows ----------------


async def test_email_verification(client: AsyncClient, register, job_recorder) -> None:
    owner = await register()
    assert (await _me(client, owner))["user"]["email_verified"] is False
    token = _link_token(job_recorder, "/verify-email?token=")
    res = await client.post("/api/v1/auth/verify-email", json={"token": token})
    assert res.json()["email_verified"] is True
    again = await client.post("/api/v1/auth/verify-email", json={"token": token})
    assert again.status_code == 400


async def test_password_reset(client: AsyncClient, register, job_recorder) -> None:
    owner = await register()
    job_recorder.calls.clear()
    unknown = await client.post("/api/v1/auth/password/forgot", json={"email": "no@acme.com"})
    known = await client.post("/api/v1/auth/password/forgot", json={"email": owner.email})
    # Same answer either way, and only the real account gets an e-mail.
    assert unknown.json() == known.json()
    assert [a[0] for a in job_recorder.named(jobs.SEND_EMAIL)] == [owner.email]
    token = _link_token(job_recorder, "/reset-password?token=")
    res = await client.post(
        "/api/v1/auth/password/reset", json={"token": token, "password": "a brand new secret"}
    )
    assert res.status_code == 200
    # Old sessions are revoked; the new password works.
    old = await client.post("/api/v1/auth/refresh", json={"refresh_token": owner.refresh_token})
    assert old.status_code == 401
    login = await client.post(
        "/api/v1/auth/login", json={"email": owner.email, "password": "a brand new secret"}
    )
    assert login.status_code == 200
    reused = await client.post(
        "/api/v1/auth/password/reset", json={"token": token, "password": "yet another secret"}
    )
    assert reused.status_code == 400


async def test_change_password_needs_the_current_one(client: AsyncClient, register) -> None:
    owner = await register()
    wrong = await client.patch(
        "/api/v1/auth/me",
        json={"current_password": "nope", "new_password": "a brand new secret"},
        headers=owner.headers,
    )
    assert wrong.status_code == 403
    ok = await client.patch(
        "/api/v1/auth/me",
        json={
            "name": "Renamed",
            "current_password": PASSWORD,
            "new_password": "a brand new secret",
        },
        headers=owner.headers,
    )
    assert ok.json()["name"] == "Renamed"


async def test_delete_account_and_workspace(
    client: AsyncClient, register, join, owner_engine
) -> None:
    owner = await register()
    agent = await join(owner, "agent@acme.com", "agent")
    # The only owner of a shared workspace must hand it over first.
    blocked = await client.request(
        "DELETE", "/api/v1/auth/me", json={"password": PASSWORD}, headers=owner.headers
    )
    assert blocked.status_code == 400
    assert blocked.json()["code"] == "last_owner"
    gone = await client.request(
        "DELETE", "/api/v1/auth/me", json={"password": PASSWORD}, headers=agent.headers
    )
    assert gone.status_code == 204

    wrong_name = await client.request(
        "DELETE", "/api/v1/tenant", json={"confirm_name": "acme"}, headers=owner.headers
    )
    assert wrong_name.status_code == 400
    ok = await client.request(
        "DELETE", "/api/v1/tenant", json={"confirm_name": "Acme"}, headers=owner.headers
    )
    assert ok.status_code == 204
    async with owner_engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM tenants")) == 0
        assert await conn.scalar(text("SELECT count(*) FROM users")) == 1


# ---------------- FUN-03 / FUN-04 ----------------


@respx.mock
async def test_webhook_management(client: AsyncClient, register) -> None:
    owner = await register()
    hook = (
        await client.post(
            "/api/v1/webhooks",
            json={"url": "https://hooks.example.com/a", "events": ["ticket.created"]},
            headers=owner.headers,
        )
    ).json()
    base = f"/api/v1/webhooks/{hook['id']}"
    res = await client.patch(base, json={"active": False}, headers=owner.headers)
    assert res.json()["active"] is False
    rotated = (await client.post(f"{base}/rotate-secret", headers=owner.headers)).json()
    assert rotated["secret"].startswith("whsec_") and rotated["secret"] != hook["secret"]
    ping = (await client.post(f"{base}/test", headers=owner.headers)).json()
    again = await client.post(f"{base}/deliveries/{ping['id']}/redeliver", headers=owner.headers)
    assert again.status_code == 202
    assert again.json()["payload"]["id"] == ping["payload"]["id"]


async def test_members_can_leave(client: AsyncClient, register, join) -> None:
    owner = await register()
    viewer = await join(owner, "viewer@acme.com", "viewer")
    assert (
        await client.post("/api/v1/members/me/leave", headers=viewer.headers)
    ).status_code == 204
    last = await client.post("/api/v1/members/me/leave", headers=owner.headers)
    assert last.status_code == 400


# ---------------- FUN-01: two-way e-mail ----------------


def _signed(payload: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    ts = int(time.time())
    sig = hmac.new(INBOUND_SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return body, {"Helpdeck-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"}


async def test_two_way_email(
    client: AsyncClient, register, new_ticket, job_recorder, monkeypatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "inbound_email_domain", "in.helpdeck.test")
    monkeypatch.setattr(settings, "inbound_email_secret", SecretStr(INBOUND_SECRET))
    owner = await register()
    ticket = await new_ticket(owner)
    number = ticket["number"]
    job_recorder.calls.clear()
    await client.post(
        f"/api/v1/tickets/{number}/comments", json={"body": "On it!"}, headers=owner.headers
    )
    to, subject, body, reply_to = job_recorder.named(jobs.SEND_EMAIL)[-1]
    assert to == "customer@example.com" and f"[#{number}]" in subject and "On it!" in body
    assert reply_to.endswith("@in.helpdeck.test")

    # The requester answers by e-mail: a requester comment, and the ticket reopens.
    payload = {
        "from": "Customer@Example.com",
        "to": [reply_to.upper()],
        "subject": "Re: help",
        "text": "Still broken.\n\nOn Monday, Support wrote:\n> On it!",
    }
    raw, headers = _signed(payload)
    res = await client.post("/api/v1/inbound/email", content=raw, headers=headers)
    assert res.json() == {"status": "comment_added", "ticket": number}
    comments = (
        await client.get(f"/api/v1/tickets/{number}/comments", headers=owner.headers)
    ).json()
    assert comments[-1]["author_type"] == "requester"
    assert comments[-1]["body"] == "Still broken."
    assert (await client.get(f"/api/v1/tickets/{number}", headers=owner.headers)).json()[
        "status"
    ] == "open"

    # Someone else, a tampered token or a bad signature changes nothing.
    raw, headers = _signed({**payload, "from": "mallory@evil.example"})
    res = await client.post("/api/v1/inbound/email", content=raw, headers=headers)
    assert res.json()["status"] == "ignored"
    raw, headers = _signed({**payload, "to": [reply_to.replace("reply+t", "reply+ta")]})
    assert (await client.post("/api/v1/inbound/email", content=raw, headers=headers)).json()[
        "status"
    ] == "ignored"
    raw, headers = _signed(payload)
    headers["Helpdeck-Signature"] = headers["Helpdeck-Signature"][:-4] + "0000"
    assert (
        await client.post("/api/v1/inbound/email", content=raw, headers=headers)
    ).status_code == 401

    # Mail to the workspace address opens a ticket.
    tenant = (await client.get("/api/v1/tenant", headers=owner.headers)).json()
    raw, headers = _signed(
        {
            "from": "new@client.example",
            "to": [tenant["inbound_address"]],
            "subject": "Hello",
            "text": "Hi",
        }
    )
    res = await client.post("/api/v1/inbound/email", content=raw, headers=headers)
    assert res.json()["status"] == "ticket_created"


def test_reply_address_tokens_are_signed_and_short(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "inbound_email_domain", "in.helpdeck.test")
    monkeypatch.setattr(settings, "inbound_email_secret", SecretStr(INBOUND_SECRET))
    tenant = uuid.uuid4()
    address = mail_channel.ticket_reply_address(tenant, 2_000_000_000)
    assert address is not None and len(address.split("@")[0]) <= 64
    parsed = mail_channel.parse(address)
    assert parsed == mail_channel.Destination(tenant, 2_000_000_000)
    monkeypatch.setattr(settings, "inbound_email_secret", SecretStr("another-secret-entirely-123"))
    assert mail_channel.parse(address) is None


# ---------------- SEC-06: one private sandbox per demo visitor ----------------


async def test_demo_sandboxes_are_private_and_expire(
    client: AsyncClient, register, owner_engine, monkeypatch
) -> None:
    settings = get_settings()
    assert (await client.post("/api/v1/demo/session")).status_code == 404
    monkeypatch.setattr(settings, "demo_mode", True)
    monkeypatch.setattr(settings, "cron_secret", SecretStr("cron-test-secret"))
    other = await register()

    first = (await client.post("/api/v1/demo/session")).json()
    second = (await client.post("/api/v1/demo/session")).json()
    a = {"Authorization": f"Bearer {first['access_token']}"}
    b = {"Authorization": f"Bearer {second['access_token']}"}
    me_a = (await client.get("/api/v1/auth/me", headers=a)).json()
    me_b = (await client.get("/api/v1/auth/me", headers=b)).json()
    assert me_a["tenant"]["role"] == "owner" and me_a["user"]["is_demo"] is True
    assert me_a["tenant"]["id"] != me_b["tenant"]["id"]
    assert len((await client.get("/api/v1/tickets", headers=a)).json()["items"]) == 22

    # What one visitor does is invisible to the next one.
    await client.delete("/api/v1/tickets/1", headers=a)
    await client.patch("/api/v1/tenant", json={"name": "Vandalised"}, headers=a)
    assert (await client.get("/api/v1/tickets/1", headers=b)).status_code == 200
    assert (await client.get("/api/v1/tenant", headers=b)).json()["name"] == "Northwind Outfitters"

    async with owner_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tenants SET demo_expires_at = now() - interval '1 minute' WHERE id = :t"),
            {"t": me_a["tenant"]["id"]},
        )
        await conn.execute(
            text(
                "UPDATE users SET demo_expires_at = now() - interval '1 minute' WHERE email LIKE :p"
            ),
            {"p": f"%{me_a['user']['email'].split('-')[1]}"},
        )
    res = await client.get(
        "/api/v1/internal/cron", headers={"Authorization": "Bearer cron-test-secret"}
    )
    assert res.json()["demo_sandboxes_removed"] == 1
    assert (await client.get("/api/v1/auth/me", headers=a)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=b)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=other.headers)).status_code == 200


async def test_demo_session_is_rate_limited(client: AsyncClient, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    codes = [(await client.post("/api/v1/demo/session")).status_code for _ in range(11)]
    assert codes[:10] == [201] * 10 and codes[10] == 429


# ---------------- OBS-04: no personal data or one-time links in logs ----------------


def test_logged_emails_are_masked(monkeypatch, capsys) -> None:
    from app.services import job_runner

    settings = get_settings()
    monkeypatch.setattr(settings, "email_backend", "log")
    monkeypatch.setattr(settings, "environment", "production")
    job_runner.send_email_sync("camila.r@example.com", "Reset", "secret link token=abc")
    out = capsys.readouterr().out
    assert "c***@example.com" in out and "camila.r" not in out and "token=abc" not in out


# ---------------- BUG-10 is covered in test_github_oauth; SEC-05 in test_security ----------


async def test_inbound_disabled_by_default(client: AsyncClient) -> None:
    res = await client.post("/api/v1/inbound/email", content=b"{}")
    assert res.status_code == 404


async def test_webhook_destination_errors_are_generic(monkeypatch) -> None:
    from app.services import webhook_delivery

    assert datetime.now(UTC)  # keep imports honest
    monkeypatch.setattr(get_settings(), "webhook_allowed_hosts", [])

    async def getaddrinfo(*_: object, **__: object) -> list[Any]:
        raise __import__("socket").gaierror("nope")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    try:
        await webhook_delivery.ensure_public_destination("https://internal-only.test/x")
    except webhook_delivery.BlockedDestination as exc:
        assert "not a reachable public address" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("should be blocked")
    assert httpx  # used by respx-decorated tests above
