"""Thin seam between request handlers and background work.

Handlers call ``enqueue`` from an after-commit hook. Depending on ``job_mode`` the job goes to
Celery, or runs in-process (the returned coroutine is awaited by the unit of work). Tests swap
the dispatcher to capture jobs.
"""

from collections.abc import Awaitable, Callable
from typing import Any

Dispatcher = Callable[[str, tuple[Any, ...]], Awaitable[None] | None]

SEND_EMAIL = "helpdeck.send_email"
DELIVER_WEBHOOK = "helpdeck.deliver_webhook"
CHECK_SLA = "helpdeck.check_sla"
RETRY_PENDING_WEBHOOKS = "helpdeck.retry_pending_webhooks"


def _celery_dispatch(task_name: str, args: tuple[Any, ...]) -> None:
    from app.worker.celery_app import celery_app

    celery_app.send_task(task_name, args=list(args))


async def _inline_dispatch(task_name: str, args: tuple[Any, ...]) -> None:
    import structlog

    from app.db.session import get_sessionmaker
    from app.services import job_runner

    try:
        if task_name == SEND_EMAIL:
            await job_runner.send_email(*args)
        elif task_name == DELIVER_WEBHOOK:
            # One attempt now; failures are retried by the scheduled sweep.
            await job_runner.deliver_webhook(get_sessionmaker(), *args)
        else:
            raise ValueError(f"Unknown inline job {task_name}")
    except Exception:
        # The request already committed; a failed side effect must not turn it into an error.
        structlog.get_logger("jobs").exception("inline_job.failed", task=task_name)


def _default_dispatcher() -> Dispatcher:
    from app.core.config import get_settings

    return _inline_dispatch if get_settings().job_mode == "inline" else _celery_dispatch


_dispatcher: Dispatcher | None = None


def set_dispatcher(dispatcher: Dispatcher | None) -> None:
    global _dispatcher
    _dispatcher = dispatcher


def enqueue(task_name: str, *args: Any) -> Awaitable[None] | None:
    return (_dispatcher or _default_dispatcher())(task_name, args)
