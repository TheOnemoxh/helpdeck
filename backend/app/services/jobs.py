"""Thin seam between request handlers and Celery, so handlers never import Celery directly
and tests can capture jobs instead of running a broker."""

from collections.abc import Callable
from typing import Any

Dispatcher = Callable[[str, tuple[Any, ...]], None]


def _celery_dispatch(task_name: str, args: tuple[Any, ...]) -> None:
    from app.worker.celery_app import celery_app

    celery_app.send_task(task_name, args=list(args))


_dispatcher: Dispatcher = _celery_dispatch


def set_dispatcher(dispatcher: Dispatcher) -> None:
    global _dispatcher
    _dispatcher = dispatcher


def enqueue(task_name: str, *args: Any) -> None:
    _dispatcher(task_name, args)


SEND_EMAIL = "helpdeck.send_email"
DELIVER_WEBHOOK = "helpdeck.deliver_webhook"
CHECK_SLA = "helpdeck.check_sla"
RETRY_PENDING_WEBHOOKS = "helpdeck.retry_pending_webhooks"
