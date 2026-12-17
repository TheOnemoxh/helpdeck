"""Job bodies as plain async functions.

Celery tasks wrap them on a worker; in ``inline`` job mode the API awaits them right after the
request's transaction commits. Either way, the same code sends the e-mail or the webhook.
"""

import asyncio
import smtplib
import uuid
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db.session import set_tenant
from app.models import Tenant, WebhookDelivery
from app.models.enums import DeliveryStatus
from app.services import sla, webhook_delivery

log = structlog.get_logger("jobs")


def send_email_sync(to: str, subject: str, body: str) -> None:
    settings = get_settings()
    if settings.email_backend == "log":
        log.info("email.logged", to=to, subject=subject, body=body)
        return
    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        smtp.send_message(message)
    log.info("email.sent", to=to, subject=subject)


async def send_email(to: str, subject: str, body: str) -> None:
    await asyncio.to_thread(send_email_sync, to, subject, body)


async def deliver_webhook(
    maker: async_sessionmaker[AsyncSession], tenant_id: str, delivery_id: str
) -> tuple[str, float | None]:
    """One delivery attempt. Returns the status and, if it should be retried, the delay."""
    async with maker() as session, session.begin(), httpx.AsyncClient() as client:
        delivery = await webhook_delivery.deliver(
            session, uuid.UUID(tenant_id), uuid.UUID(delivery_id), client
        )
        if delivery is None:
            return "missing", None
        delay = None
        if delivery.status is DeliveryStatus.PENDING and delivery.next_attempt_at:
            delay = (delivery.next_attempt_at - datetime.now(UTC)).total_seconds()
        return delivery.status.value, delay


async def check_sla(maker: async_sessionmaker[AsyncSession]) -> int:
    breached = await sla.check_all(maker)
    if breached:
        log.info("sla.breached", count=breached)
    return breached


async def due_webhook_deliveries(
    maker: async_sessionmaker[AsyncSession],
) -> list[tuple[str, str]]:
    """Pending deliveries whose retry time has come, or whose job was lost."""
    found: list[tuple[str, str]] = []
    stale_before = datetime.now(UTC) - timedelta(minutes=5)
    async with maker() as session:
        tenant_ids = (await session.scalars(select(Tenant.id))).all()
    for tenant_id in tenant_ids:
        async with maker() as session, session.begin():
            await set_tenant(session, tenant_id)
            rows = await session.scalars(
                select(WebhookDelivery.id).where(
                    WebhookDelivery.status == DeliveryStatus.PENDING,
                    (
                        WebhookDelivery.next_attempt_at.is_(None)
                        & (WebhookDelivery.created_at < stale_before)
                    )
                    | (WebhookDelivery.next_attempt_at < datetime.now(UTC)),
                )
            )
            found += [(str(tenant_id), str(d)) for d in rows.all()]
    return found
