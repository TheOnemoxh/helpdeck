"""Domain events fan out to tenant webhooks through an outbox table."""

import uuid
from datetime import UTC, datetime
from functools import partial
from typing import Any

from sqlalchemy import select

from app.db.session import UnitOfWork
from app.models import WebhookDelivery, WebhookEndpoint
from app.services import jobs

EVENT_TYPES = (
    "ticket.created",
    "ticket.updated",
    "ticket.commented",
    "ticket.sla_breached",
    "member.joined",
)


async def emit(uow: UnitOfWork, tenant_id: uuid.UUID, event: str, data: dict[str, Any]) -> int:
    endpoints = (
        await uow.session.scalars(
            select(WebhookEndpoint).where(
                WebhookEndpoint.active.is_(True), WebhookEndpoint.events.contains([event])
            )
        )
    ).all()
    deliveries = []
    for endpoint in endpoints:
        delivery = WebhookDelivery(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            endpoint_id=endpoint.id,
            event=event,
            payload={
                "id": str(uuid.uuid4()),
                "type": event,
                "created_at": datetime.now(UTC).isoformat(),
                "data": data,
            },
        )
        uow.session.add(delivery)
        deliveries.append(delivery)
    for delivery in deliveries:
        uow.after_commit(
            partial(jobs.enqueue, jobs.DELIVER_WEBHOOK, str(tenant_id), str(delivery.id))
        )
    return len(deliveries)
