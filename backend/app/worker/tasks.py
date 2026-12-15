import asyncio
import smtplib
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db.session import make_worker_sessionmaker, set_tenant
from app.models import Tenant, WebhookDelivery
from app.models.enums import DeliveryStatus
from app.services import jobs, sla, webhook_delivery
from app.worker.celery_app import celery_app

log = structlog.get_logger("worker")


def run[T](fn: Callable[[async_sessionmaker[AsyncSession]], Awaitable[T]]) -> T:
    async def main() -> T:
        engine, maker = make_worker_sessionmaker()
        try:
            return await fn(maker)
        finally:
            await engine.dispose()

    return asyncio.run(main())


@celery_app.task(
    name=jobs.SEND_EMAIL,
    autoretry_for=(OSError, smtplib.SMTPException),
    retry_backoff=True,
    max_retries=5,
)
def send_email(to: str, subject: str, body: str) -> None:
    settings = get_settings()
    message = EmailMessage()
    message["From"] = settings.mail_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
        smtp.send_message(message)
    log.info("email.sent", to=to, subject=subject)


@celery_app.task(name=jobs.DELIVER_WEBHOOK, bind=True, max_retries=webhook_delivery.MAX_ATTEMPTS)
def deliver_webhook(self, tenant_id: str, delivery_id: str) -> str:  # type: ignore[no-untyped-def]
    async def work(maker: async_sessionmaker[AsyncSession]) -> tuple[str, float | None]:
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

    status, delay = run(work)
    if delay is not None:
        raise self.retry(countdown=max(delay, 1))
    return status


@celery_app.task(name=jobs.CHECK_SLA)
def check_sla() -> int:
    breached = run(sla.check_all)
    if breached:
        log.info("sla.breached", count=breached)
    return breached


@celery_app.task(name=jobs.RETRY_PENDING_WEBHOOKS)
def retry_pending_webhooks() -> int:
    """Safety net for the outbox: re-enqueue deliveries whose job was lost (e.g. broker restart)."""

    async def work(maker: async_sessionmaker[AsyncSession]) -> list[tuple[str, str]]:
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
                        | (WebhookDelivery.next_attempt_at < stale_before),
                    )
                )
                found += [(str(tenant_id), str(d)) for d in rows.all()]
        return found

    pending = run(work)
    for tenant_id, delivery_id in pending:
        jobs.enqueue(jobs.DELIVER_WEBHOOK, tenant_id, delivery_id)
    return len(pending)
