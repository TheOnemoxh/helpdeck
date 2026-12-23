"""Scheduled work for serverless hosts, triggered by the platform's cron (e.g. Vercel Cron)."""

import hmac
from typing import Annotated

from fastapi import APIRouter, Header

from app.core.config import get_settings
from app.core.errors import NotFound, Unauthorized
from app.db.session import get_sessionmaker, unit_of_work
from app.scripts.seed import purge_expired_sandboxes, remove_shared_demo
from app.services import job_runner

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)

CRON_WEBHOOK_BATCH = 50


@router.get("/cron")
async def run_scheduled_jobs(
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, int]:
    secret = get_settings().cron_secret.get_secret_value()
    if not secret:
        raise NotFound("Not found")
    if not hmac.compare_digest(authorization or "", f"Bearer {secret}"):
        raise Unauthorized("Invalid cron secret")
    maker = get_sessionmaker()
    breached = await job_runner.check_sla(maker)
    # Bounded batch: one invocation must finish well within the function's time limit.
    due = await job_runner.due_webhook_deliveries(maker, limit=CRON_WEBHOOK_BATCH)
    for tenant_id, delivery_id in due:
        await job_runner.deliver_webhook(maker, tenant_id, delivery_id)
    sandboxes_removed = 0
    if get_settings().demo_mode:
        await remove_shared_demo(maker)
        async with unit_of_work(maker) as uow:
            sandboxes_removed = await purge_expired_sandboxes(uow.session, limit=500)
    return {
        "sla_breached": breached,
        "webhooks_retried": len(due),
        "demo_sandboxes_removed": sandboxes_removed,
    }
