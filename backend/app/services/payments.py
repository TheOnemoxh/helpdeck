"""Payment gateway seam.

Production uses Stripe (test-mode keys for the demo); tests inject a fake gateway.
"""

from typing import Any, Protocol

import stripe

from app.core.config import get_settings
from app.core.errors import ServiceUnavailable
from app.models.enums import Plan


class PaymentGateway(Protocol):
    def create_customer(self, *, email: str, name: str, tenant_id: str) -> str: ...

    def create_checkout(
        self, *, customer_id: str, plan: Plan, tenant_id: str, success_url: str, cancel_url: str
    ) -> str: ...

    def create_portal(self, *, customer_id: str, return_url: str) -> str: ...

    def parse_webhook(self, payload: bytes, signature: str) -> dict[str, Any]: ...


def price_for(plan: Plan) -> str:
    settings = get_settings()
    price = {
        Plan.PRO: settings.stripe_price_pro,
        Plan.BUSINESS: settings.stripe_price_business,
    }.get(plan, "")
    if not price:
        raise ServiceUnavailable(f"No Stripe price configured for the {plan.value} plan")
    return price


def plan_for_price(price_id: str) -> Plan | None:
    settings = get_settings()
    return {
        settings.stripe_price_pro: Plan.PRO,
        settings.stripe_price_business: Plan.BUSINESS,
    }.get(price_id)


class StripeGateway:
    def __init__(self) -> None:
        settings = get_settings()
        if not settings.stripe_enabled:
            raise ServiceUnavailable("Billing is not configured")
        self._key = settings.stripe_secret_key.get_secret_value()
        self._webhook_secret = settings.stripe_webhook_secret.get_secret_value()

    def create_customer(self, *, email: str, name: str, tenant_id: str) -> str:
        customer = stripe.Customer.create(
            api_key=self._key, email=email, name=name, metadata={"tenant_id": tenant_id}
        )
        return str(customer.id)

    def create_checkout(
        self, *, customer_id: str, plan: Plan, tenant_id: str, success_url: str, cancel_url: str
    ) -> str:
        session = stripe.checkout.Session.create(
            api_key=self._key,
            mode="subscription",
            customer=customer_id,
            client_reference_id=tenant_id,
            line_items=[{"price": price_for(plan), "quantity": 1}],
            success_url=success_url,
            cancel_url=cancel_url,
            metadata={"tenant_id": tenant_id, "plan": plan.value},
            subscription_data={"metadata": {"tenant_id": tenant_id, "plan": plan.value}},
        )
        return str(session.url)

    def create_portal(self, *, customer_id: str, return_url: str) -> str:
        portal = stripe.billing_portal.Session.create(
            api_key=self._key, customer=customer_id, return_url=return_url
        )
        return str(portal.url)

    def parse_webhook(self, payload: bytes, signature: str) -> dict[str, Any]:
        event = stripe.Webhook.construct_event(payload, signature, self._webhook_secret)
        return event.to_dict()  # type: ignore[no-any-return]


def get_payment_gateway() -> PaymentGateway:
    return StripeGateway()
