import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import func, select

from app.api.deps import Principal, UoW, client_ip, require
from app.core.errors import NotFound, PlanLimitReached
from app.core.permissions import Permission
from app.core.plans import PLAN_LIMITS
from app.core.security import new_opaque_token
from app.models import WebhookDelivery, WebhookEndpoint
from app.schemas.webhooks import DeliveryOut, WebhookCreate, WebhookCreated, WebhookOut
from app.services import audit, jobs
from app.services import tenants as tenant_service
from app.services.events import EVENT_TYPES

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
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id)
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


async def _endpoint(uow: UoW, webhook_id: uuid.UUID) -> WebhookEndpoint:
    endpoint = await uow.session.get(WebhookEndpoint, webhook_id)
    if endpoint is None:
        raise NotFound("Webhook not found")
    return endpoint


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


@router.post("/{webhook_id}/test", response_model=DeliveryOut, status_code=status.HTTP_202_ACCEPTED)
async def send_test(webhook_id: uuid.UUID, uow: UoW, principal: Admin) -> WebhookDelivery:
    endpoint = await _endpoint(uow, webhook_id)
    delivery = WebhookDelivery(
        id=uuid.uuid4(),
        tenant_id=principal.tenant_id,
        endpoint_id=endpoint.id,
        event="ping",
        payload={
            "id": str(uuid.uuid4()),
            "type": "ping",
            "created_at": datetime.now(UTC).isoformat(),
            "data": {"message": "Hello from Helpdeck"},
        },
    )
    uow.session.add(delivery)
    await uow.session.flush()
    await uow.session.refresh(delivery)
    tid, did = str(principal.tenant_id), str(delivery.id)
    uow.after_commit(lambda: jobs.enqueue(jobs.DELIVER_WEBHOOK, tid, did))
    return delivery
