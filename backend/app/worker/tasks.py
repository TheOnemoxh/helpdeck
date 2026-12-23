import asyncio
import smtplib
from collections.abc import Awaitable, Callable
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.session import make_worker_sessionmaker
from app.services import job_runner, jobs, webhook_delivery
from app.worker.celery_app import celery_app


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
def send_email(to: str, subject: str, body: str, reply_to: str | None = None) -> None:
    job_runner.send_email_sync(to, subject, body, reply_to)


@celery_app.task(name=jobs.DELIVER_WEBHOOK, bind=True, max_retries=webhook_delivery.MAX_ATTEMPTS)
def deliver_webhook(self, tenant_id: str, delivery_id: str) -> str:  # type: ignore[no-untyped-def]
    status, delay = run(lambda maker: job_runner.deliver_webhook(maker, tenant_id, delivery_id))
    if delay is not None:
        raise self.retry(countdown=max(delay, 1))
    return status


@celery_app.task(name=jobs.CHECK_SLA)
def check_sla() -> int:
    return run(job_runner.check_sla)


SWEEP_GRACE = timedelta(minutes=10)


@celery_app.task(name=jobs.RETRY_PENDING_WEBHOOKS)
def retry_pending_webhooks() -> int:
    """Safety net for the outbox: re-enqueue deliveries whose job or scheduled retry was lost.

    Retries normally come from the delivery task itself; the grace period keeps this sweep
    from doubling an attempt that is merely about to run.
    """
    pending = run(lambda maker: job_runner.due_webhook_deliveries(maker, grace=SWEEP_GRACE))
    for tenant_id, delivery_id in pending:
        jobs.enqueue(jobs.DELIVER_WEBHOOK, tenant_id, delivery_id)
    return len(pending)
