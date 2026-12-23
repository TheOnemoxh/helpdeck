import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import func, select

from app.api.deps import Principal, UoW, client_ip, require
from app.core.errors import AppError, NotFound, PlanLimitReached
from app.core.permissions import Permission
from app.core.plans import PLAN_LIMITS
from app.core.security import new_opaque_token
from app.models import WebhookDelivery, WebhookEndpoint
from app.schemas.webhooks import (
    DeliveryOut,
    WebhookCreate,
    WebhookCreated,
    WebhookOut,
    WebhookSecret,
    WebhookUpdate,
)
from app.services import audit, jobs
from app.services import tenants as tenant_service
from app.services.events import EVENT_TYPES
from app.services.webhook_delivery import BlockedDestination, ensure_public_destination

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

Admin = Annotated[Principal, Depends(require(Permission.WEBHOOK_MANAGE))]


@router.get("/event-types", response_model=list[str])
async def event_types(_: Admin) -> list[str]:
    return list(EVENT_TYPES)


@router.get("", response_model=list[WebhookOut])
async def list_webhooks(uow: UoW, _: Admin) -> list[WebhookEndpoint]:
    rows = await uow.session.scalars(
        select(WebhookEndpoint).order_by(WebhookEndpoint.created_at.desc())
    )
    return list(rows.all())


@router.post("", response_model=WebhookCreated, status_code=status.HTTP_201_CREATED)
async def create_webhook(
    body: WebhookCreate, uow: UoW, principal: Admin, request: Request
) -> WebhookCreated:
    await _check_destination(str(body.url))
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id, lock=True)
    count = await uow.session.scalar(select(func.count()).select_from(WebhookEndpoint))
    if (count or 0) >= PLAN_LIMITS[tenant.plan].webhooks:
        raise PlanLimitReached("Webhook limit reached for your plan")
    endpoint = WebhookEndpoint(
        tenant_id=principal.tenant_id,
        url=str(body.url),
        secret=f"whsec_{new_opaque_token(24)}",
        events=body.events,
    )
    uow.session.add(endpoint)
    await uow.session.flush()
    await uow.session.refresh(endpoint)
    audit.record(
        uow,
        principal,
        "webhook.created",
        target_type="webhook",
        target_id=endpoint.id,
        data={"url": endpoint.url, "events": body.events},
        ip=client_ip(request),
    )
    return WebhookCreated(
        **WebhookOut.model_validate(endpoint).model_dump(), secret=endpoint.secret
    )


async def _check_destination(url: str) -> None:
    # Checked when saved too, not only when delivering, so a mistake shows up at once.
    try:
        await ensure_public_destination(url)
    except BlockedDestination as exc:
        raise AppError(str(exc), code="destination_not_allowed") from exc


async def _endpoint(uow: UoW, webhook_id: uuid.UUID) -> WebhookEndpoint:
    endpoint = await uow.session.get(WebhookEndpoint, webhook_id)
    if endpoint is None:
        raise NotFound("Webhook not found")
    return endpoint


@router.patch("/{webhook_id}", response_model=WebhookOut)
async def update_webhook(
    webhook_id: uuid.UUID, body: WebhookUpdate, uow: UoW, principal: Admin, request: Request
) -> WebhookEndpoint:
    endpoint = await _endpoint(uow, webhook_id)
    changes: dict[str, object] = {}
    if body.url is not None:
        await _check_destination(str(body.url))
        endpoint.url = changes["url"] = str(body.url)
    if body.events is not None:
        endpoint.events = body.events
        changes["events"] = body.events
    if body.active is not None:
        endpoint.active = changes["active"] = body.active
    audit.record(
        uow,
        principal,
        "webhook.updated",
        target_type="webhook",
        target_id=webhook_id,
        data=changes,
        ip=client_ip(request),
    )
    await uow.session.flush()
    await uow.session.refresh(endpoint)
    return endpoint


@router.post("/{webhook_id}/rotate-secret", response_model=WebhookSecret)
async def rotate_secret(
    webhook_id: uuid.UUID, uow: UoW, principal: Admin, request: Request
) -> WebhookSecret:
    """Issues a new signing secret; the old one stops working immediately."""
    endpoint = await _endpoint(uow, webhook_id)
    endpoint.secret = f"whsec_{new_opaque_token(24)}"
    audit.record(
        uow,
        principal,
        "webhook.secret_rotated",
        target_type="webhook",
        target_id=webhook_id,
        ip=client_ip(request),
    )
    return WebhookSecret(secret=endpoint.secret)


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook(
    webhook_id: uuid.UUID, uow: UoW, principal: Admin, request: Request
) -> Response:
    endpoint = await _endpoint(uow, webhook_id)
    await uow.session.delete(endpoint)
    audit.record(
        uow,
        principal,
        "webhook.deleted",
        target_type="webhook",
        target_id=webhook_id,
        ip=client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{webhook_id}/deliveries", response_model=list[DeliveryOut])
async def list_deliveries(
    webhook_id: uuid.UUID, uow: UoW, _: Admin, limit: int = Query(default=50, ge=1, le=200)
) -> list[WebhookDelivery]:
    await _endpoint(uow, webhook_id)
    rows = await uow.session.scalars(
        select(WebhookDelivery)
        .where(WebhookDelivery.endpoint_id == webhook_id)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(limit)
    )
    return list(rows.all())


@router.post(
    "/{webhook_id}/deliveries/{delivery_id}/redeliver",
    response_model=DeliveryOut,
    status_code=status.HTTP_202_ACCEPTED,
)
async def redeliver(
    webhook_id: uuid.UUID, delivery_id: uuid.UUID, uow: UoW, principal: Admin
) -> WebhookDelivery:
    """Sends a past event again as a new delivery (same event id, so receivers can dedupe)."""
    endpoint = await _endpoint(uow, webhook_id)
    original = await uow.session.get(WebhookDelivery, delivery_id)
    if original is None or original.endpoint_id != endpoint.id:
        raise NotFound("Delivery not found")
    return await _queue(uow, principal, endpoint, original.event, original.payload)


@router.post("/{webhook_id}/test", response_model=DeliveryOut, status_code=status.HTTP_202_ACCEPTED)
async def send_test(webhook_id: uuid.UUID, uow: UoW, principal: Admin) -> WebhookDelivery:
    endpoint = await _endpoint(uow, webhook_id)
    payload: dict[str, object] = {
        "id": str(uuid.uuid4()),
        "type": "ping",
        "created_at": datetime.now(UTC).isoformat(),
        "data": {"message": "Hello from Helpdeck"},
    }
    return await _queue(uow, principal, endpoint, "ping", payload)


async def _queue(
    uow: UoW,
    principal: Principal,
    endpoint: WebhookEndpoint,
    event: str,
    payload: dict[str, Any],
) -> WebhookDelivery:
    delivery = WebhookDelivery(
        id=uuid.uuid4(),
        tenant_id=principal.tenant_id,
        endpoint_id=endpoint.id,
        event=event,
        payload=payload,
    )
    uow.session.add(delivery)
    await uow.session.flush()
    await uow.session.refresh(delivery)
    tid, did = str(principal.tenant_id), str(delivery.id)
    uow.after_commit(lambda: jobs.enqueue(jobs.DELIVER_WEBHOOK, tid, did))
    return delivery
