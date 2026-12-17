"""Scheduled work for serverless hosts, triggered by the platform's cron (e.g. Vercel Cron)."""

import hmac
from typing import Annotated

from fastapi import APIRouter, Header

from app.core.config import get_settings
from app.core.errors import NotFound, Unauthorized
from app.db.session import get_sessionmaker
from app.scripts.seed import reset_demo
from app.services import job_runner

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)


@router.get("/cron")
async def run_scheduled_jobs(
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, int | bool]:
    secret = get_settings().cron_secret.get_secret_value()
    if not secret:
        raise NotFound("Not found")
    if not hmac.compare_digest(authorization or "", f"Bearer {secret}"):
        raise Unauthorized("Invalid cron secret")
    maker = get_sessionmaker()
    breached = await job_runner.check_sla(maker)
    due = await job_runner.due_webhook_deliveries(maker)
    for tenant_id, delivery_id in due:
        await job_runner.deliver_webhook(maker, tenant_id, delivery_id)
    demo_reset = False
    if get_settings().demo_mode:  # the public demo starts fresh every day
        await reset_demo(maker)
        demo_reset = True
    return {"sla_breached": breached, "webhooks_retried": len(due), "demo_reset": demo_reset}
