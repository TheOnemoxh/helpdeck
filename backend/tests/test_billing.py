import json
import time
from typing import Any

import pytest
import stripe
from httpx import AsyncClient

from app.core.config import get_settings
from app.main import app
from app.models.enums import Plan
from app.services.payments import StripeGateway, get_payment_gateway

WEBHOOK_SECRET = "whsec_test_secret"


class FakeGateway:
    def __init__(self) -> None:
        self.checkouts: list[dict[str, Any]] = []

    def create_customer(self, *, email: str, name: str, tenant_id: str) -> str:
        return f"cus_{tenant_id[:8]}"

    def create_checkout(self, **kwargs: Any) -> str:
        self.checkouts.append(kwargs)
        return "https://checkout.stripe.test/session"

    def create_portal(self, *, customer_id: str, return_url: str) -> str:
        return "https://billing.stripe.test/portal"

    def parse_webhook(self, payload: bytes, signature: str) -> dict[str, Any]:
        if signature != "valid":
            raise stripe.SignatureVerificationError("bad", signature)
        return json.loads(payload)  # type: ignore[no-any-return]


@pytest.fixture
def gateway():
    fake = FakeGateway()
    app.dependency_overrides[get_payment_gateway] = lambda: fake
    yield fake
    app.dependency_overrides.clear()


def _event(event_id: str, type_: str, obj: dict[str, Any], created: int | None = None) -> bytes:
    return json.dumps(
        {
            "id": event_id,
            "type": type_,
            "created": created or int(time.time()),
            "data": {"object": obj},
        }
    ).encode()


async def _post_event(client: AsyncClient, payload: bytes, signature: str = "valid"):
    return await client.post(
        "/api/v1/billing/webhook", content=payload, headers={"Stripe-Signature": signature}
    )


async def test_overview_shows_plan_and_usage(client: AsyncClient, register, new_ticket) -> None:
    owner = await register()
    await new_ticket(owner)
    body = (await client.get("/api/v1/billing", headers=owner.headers)).json()
    assert body["plan"] == "free"
    assert body["seats_used"] == 1
    assert body["tickets_this_month"] == 1
    assert [p["plan"] for p in body["plans"]] == ["free", "pro", "business"]


async def test_checkout_creates_customer_once(client: AsyncClient, register, gateway) -> None:
    owner = await register()
    res = await client.post("/api/v1/billing/checkout", json={"plan": "pro"}, headers=owner.headers)
    assert res.json() == {"url": "https://checkout.stripe.test/session"}
    await client.post("/api/v1/billing/checkout", json={"plan": "business"}, headers=owner.headers)
    customers = {c["customer_id"] for c in gateway.checkouts}
    assert len(customers) == 1
    assert gateway.checkouts[0]["plan"] is Plan.PRO
    free = await client.post(
        "/api/v1/billing/checkout", json={"plan": "free"}, headers=owner.headers
    )
    assert free.status_code == 400


async def test_billing_unconfigured_returns_503(client: AsyncClient, register) -> None:
    owner = await register()
    res = await client.post("/api/v1/billing/checkout", json={"plan": "pro"}, headers=owner.headers)
    assert res.status_code == 503


async def test_webhook_rejects_bad_signature(client: AsyncClient, gateway) -> None:
    res = await _post_event(client, _event("evt_1", "checkout.session.completed", {}), "forged")
    assert res.status_code == 401


async def test_subscription_lifecycle(client: AsyncClient, register, gateway) -> None:
    owner = await register()
    me = (await client.get("/api/v1/auth/me", headers=owner.headers)).json()
    tenant_id = me["tenant"]["id"]

    completed = _event(
        "evt_1",
        "checkout.session.completed",
        {
            "client_reference_id": tenant_id,
            "customer": "cus_123",
            "subscription": "sub_1",
            "payment_status": "paid",
            "metadata": {"plan": "pro"},
        },
    )
    assert (await _post_event(client, completed)).json() == {"status": "processed"}
    assert (await client.get("/api/v1/billing", headers=owner.headers)).json()["plan"] == "pro"
    # Stripe retries webhooks; the same event id is processed once.
    assert (await _post_event(client, completed)).json() == {"status": "duplicate"}

    period_end = int(time.time()) + 30 * 86400
    updated = _event(
        "evt_2",
        "customer.subscription.updated",
        {
            "id": "sub_1",
            "customer": "cus_123",
            "status": "active",
            "metadata": {"plan": "business"},
            "items": {
                "data": [{"price": {"id": "price_unknown"}, "current_period_end": period_end}]
            },
        },
    )
    await _post_event(client, updated)
    billing = (await client.get("/api/v1/billing", headers=owner.headers)).json()
    assert billing["plan"] == "business"
    assert billing["current_period_end"] is not None

    deleted = _event(
        "evt_3", "customer.subscription.deleted", {"id": "sub_1", "customer": "cus_123"}
    )
    await _post_event(client, deleted)
    billing = (await client.get("/api/v1/billing", headers=owner.headers)).json()
    assert billing["plan"] == "free"
    assert billing["subscription_status"] == "canceled"

    actions = [
        e["data"]["to"]
        for e in (
            await client.get(
                "/api/v1/audit-events",
                params={"action": "billing.plan_changed"},
                headers=owner.headers,
            )
        ).json()["items"]
    ]
    assert actions == ["free", "business", "pro"]


async def test_upgrade_raises_limits(client: AsyncClient, register, gateway) -> None:
    owner = await register()
    tenant_id = (await client.get("/api/v1/auth/me", headers=owner.headers)).json()["tenant"]["id"]
    assert (
        await client.post("/api/v1/api-keys", json={"name": "a"}, headers=owner.headers)
    ).status_code == 201
    assert (
        await client.post("/api/v1/api-keys", json={"name": "b"}, headers=owner.headers)
    ).status_code == 402
    await _post_event(
        client,
        _event(
            "evt_9",
            "checkout.session.completed",
            {
                "client_reference_id": tenant_id,
                "customer": "cus_9",
                "payment_status": "paid",
                "metadata": {"plan": "pro"},
            },
        ),
    )
    assert (
        await client.post("/api/v1/api-keys", json={"name": "b"}, headers=owner.headers)
    ).status_code == 201


def test_real_stripe_signature_verification(monkeypatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(
        settings, "stripe_secret_key", type(settings.stripe_secret_key)("sk_test_x")
    )
    monkeypatch.setattr(
        settings, "stripe_webhook_secret", type(settings.stripe_webhook_secret)(WEBHOOK_SECRET)
    )
    payload = _event("evt_sig", "ping", {}).decode()
    timestamp = int(time.time())
    import hashlib
    import hmac

    sig = hmac.new(
        WEBHOOK_SECRET.encode(), f"{timestamp}.{payload}".encode(), hashlib.sha256
    ).hexdigest()
    gw = StripeGateway()
    event = gw.parse_webhook(payload.encode(), f"t={timestamp},v1={sig}")
    assert event["id"] == "evt_sig"
    with pytest.raises(stripe.SignatureVerificationError):
        gw.parse_webhook(payload.encode(), f"t={timestamp},v1={'0' * 64}")
