import asyncio
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

import stripe
import structlog
from fastapi import APIRouter, Depends, Header, Request, status
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.api.deps import Principal, UoW, require
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, Unauthorized
from app.core.permissions import Permission
from app.core.plans import PLAN_LIMITS
from app.db.session import set_tenant
from app.models import Membership, StripeEvent, Tenant, Ticket, User
from app.models.enums import Plan, Role
from app.schemas.billing import BillingOut, CheckoutIn, PlanInfo, RedirectOut
from app.services import audit
from app.services import tenants as tenant_service
from app.services.payments import PaymentGateway, get_payment_gateway, plan_for_price

router = APIRouter(prefix="/billing", tags=["billing"])
log = structlog.get_logger("billing")

Reader = Annotated[Principal, Depends(require(Permission.MEMBER_READ))]
Owner = Annotated[Principal, Depends(require(Permission.BILLING_MANAGE))]
Gateway = Annotated[PaymentGateway, Depends(get_payment_gateway)]


@router.get("", response_model=BillingOut)
async def billing_overview(uow: UoW, principal: Reader) -> BillingOut:
    session = uow.session
    tenant = await tenant_service.get_tenant(session, principal.tenant_id)
    month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    seats = await session.scalar(select(func.count()).select_from(Membership))
    tickets = await session.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.created_at >= month_start)
    )
    return BillingOut(
        plan=tenant.plan,
        subscription_status=tenant.subscription_status,
        current_period_end=tenant.current_period_end,
        seats_used=seats or 0,
        tickets_this_month=tickets or 0,
        plans=[
            PlanInfo(
                plan=p,
                price_usd=lim.price_usd,
                seats=lim.seats,
                tickets_per_month=lim.tickets_per_month,
                webhooks=lim.webhooks,
                api_keys=lim.api_keys,
            )
            for p, lim in PLAN_LIMITS.items()
        ],
        billing_enabled=get_settings().stripe_enabled,
        demo_mode=get_settings().demo_mode,
    )


@router.post("/checkout", response_model=RedirectOut)
async def checkout(body: CheckoutIn, uow: UoW, principal: Owner, gateway: Gateway) -> RedirectOut:
    if body.plan is Plan.FREE:
        raise AppError("Downgrade to Free from the billing portal")
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id)
    if tenant.plan == body.plan and tenant.subscription_status == "active":
        raise AppError(f"You are already on the {body.plan.value} plan")
    if tenant.stripe_customer_id is None:
        user = await uow.session.get(User, principal.user_id) if principal.user_id else None
        # The Stripe SDK is blocking: run its HTTP calls off the event loop.
        tenant.stripe_customer_id = await asyncio.to_thread(
            gateway.create_customer,
            email=user.email if user else "",
            name=tenant.name,
            tenant_id=str(tenant.id),
        )
    frontend = get_settings().frontend_url
    url = await asyncio.to_thread(
        gateway.create_checkout,
        customer_id=tenant.stripe_customer_id,
        plan=body.plan,
        tenant_id=str(tenant.id),
        success_url=f"{frontend}/billing?checkout=success",
        cancel_url=f"{frontend}/billing?checkout=cancelled",
    )
    return RedirectOut(url=url)


@router.post("/demo-plan", response_model=BillingOut)
async def switch_plan_without_payment(body: CheckoutIn, uow: UoW, principal: Owner) -> BillingOut:
    """Public demo only: changes the plan directly so visitors can see the limits change."""
    if not get_settings().demo_mode:
        raise NotFound("Not found")
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id)
    await _apply_plan(
        uow, tenant, body.plan, "active" if body.plan is not Plan.FREE else None, "demo"
    )
    await uow.session.flush()
    return await billing_overview(uow, principal)


@router.post("/portal", response_model=RedirectOut)
async def portal(uow: UoW, principal: Owner, gateway: Gateway) -> RedirectOut:
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id)
    if tenant.stripe_customer_id is None:
        raise AppError("This workspace has no billing account yet")
    url = await asyncio.to_thread(
        gateway.create_portal,
        customer_id=tenant.stripe_customer_id,
        return_url=f"{get_settings().frontend_url}/billing",
    )
    return RedirectOut(url=url)


def _period_end(subscription: dict[str, Any]) -> datetime | None:
    # Newer Stripe API versions moved current_period_end onto subscription items.
    ts = subscription.get("current_period_end")
    if ts is None:
        items = subscription.get("items", {}).get("data", [])
        ts = items[0].get("current_period_end") if items else None
    return datetime.fromtimestamp(ts, UTC) if ts else None


def _subscription_plan(subscription: dict[str, Any]) -> Plan | None:
    items = subscription.get("items", {}).get("data", [])
    if items:
        plan = plan_for_price(items[0].get("price", {}).get("id", ""))
        if plan:
            return plan
    meta = subscription.get("metadata", {}).get("plan")
    return Plan(meta) if meta in Plan._value2member_map_ else None


async def _apply_plan(
    uow: UoW, tenant: Tenant, plan: Plan, status_: str | None, event_type: str
) -> None:
    old = tenant.plan
    tenant.plan = plan
    tenant.subscription_status = status_
    await set_tenant(uow.session, tenant.id)
    system = Principal(tenant_id=tenant.id, role=Role.OWNER)
    audit.record(
        uow,
        system,
        "billing.plan_changed",
        data={"from": old.value, "to": plan.value, "status": status_, "stripe_event": event_type},
    )


@router.post("/webhook", status_code=status.HTTP_200_OK, include_in_schema=False)
async def stripe_webhook(
    request: Request,
    uow: UoW,
    gateway: Gateway,
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> dict[str, str]:
    payload = await request.body()
    try:
        event = gateway.parse_webhook(payload, stripe_signature or "")
    except (ValueError, stripe.SignatureVerificationError) as exc:
        raise Unauthorized("Invalid Stripe signature") from exc

    session = uow.session
    inserted = await session.scalar(
        insert(StripeEvent)
        .values(id=event["id"], type=event["type"])
        .on_conflict_do_nothing()
        .returning(StripeEvent.id)
    )
    if inserted is None:
        return {"status": "duplicate"}

    obj: dict[str, Any] = event["data"]["object"]
    event_type: str = event["type"]
    created = datetime.fromtimestamp(int(event.get("created") or 0), UTC)
    if event_type == "checkout.session.completed":
        tenant = await _tenant_from_reference(uow, obj.get("client_reference_id"))
        # Asynchronous payment methods complete the checkout before the money arrives; the
        # plan changes on the subscription events (or async_payment_succeeded) instead.
        if tenant is not None and obj.get("payment_status") in ("paid", "no_payment_required"):
            tenant.stripe_customer_id = obj.get("customer") or tenant.stripe_customer_id
            tenant.stripe_subscription_id = obj.get("subscription")
            meta_plan = obj.get("metadata", {}).get("plan", Plan.PRO.value)
            purchased = Plan(meta_plan) if meta_plan in Plan._value2member_map_ else Plan.PRO
            await _apply_plan(uow, tenant, purchased, "active", event_type)
    elif event_type in (
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    ):
        tenant = await session.scalar(
            select(Tenant).where(Tenant.stripe_customer_id == obj.get("customer")).with_for_update()
        )
        if tenant is None:
            return {"status": "ignored"}
        # Stripe does not guarantee order: never let an older event undo a newer one.
        if tenant.stripe_event_at is not None and created < tenant.stripe_event_at:
            log.info("stripe.event_out_of_order", type=event_type, id=event["id"])
            return {"status": "stale"}
        tenant.stripe_event_at = created
        if event_type == "customer.subscription.deleted":
            tenant.stripe_subscription_id = None
            tenant.current_period_end = None
            await _apply_plan(uow, tenant, Plan.FREE, "canceled", event_type)
        else:
            plan = _subscription_plan(obj)
            if plan is not None:
                tenant.stripe_subscription_id = obj.get("id")
                tenant.current_period_end = _period_end(obj)
                effective = (
                    plan if obj.get("status") in ("active", "trialing", "past_due") else Plan.FREE
                )
                await _apply_plan(uow, tenant, effective, obj.get("status"), event_type)
    else:
        log.info("stripe.event_ignored", type=event_type)
    return {"status": "processed"}


async def _tenant_from_reference(uow: UoW, reference: object) -> Tenant | None:
    if not isinstance(reference, str):
        return None
    try:
        tenant_id = uuid.UUID(reference)
    except ValueError:
        log.warning("stripe.bad_client_reference")
        return None
    return await uow.session.get(Tenant, tenant_id)
