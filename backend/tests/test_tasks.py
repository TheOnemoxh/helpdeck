"""The Celery task bodies, executed synchronously (no broker needed)."""

import smtplib
from email.message import EmailMessage
from typing import Any, ClassVar

import pytest

from app.services import jobs
from app.worker import tasks


class FakeSMTP:
    sent: ClassVar[list[EmailMessage]] = []

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.host, self.port = host, port

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def send_message(self, message: EmailMessage) -> None:
        FakeSMTP.sent.append(message)


def test_send_email_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    tasks.send_email.run("a@example.com", "Hello", "Body")
    message = FakeSMTP.sent[-1]
    assert message["To"] == "a@example.com"
    assert message["Subject"] == "Hello"


def test_check_sla_task_runs_without_tenants() -> None:
    assert tasks.check_sla.run() == 0


def test_retry_pending_webhooks_task(job_recorder) -> None:
    assert tasks.retry_pending_webhooks.run() == 0
    assert job_recorder.named(jobs.DELIVER_WEBHOOK) == []


def test_deliver_webhook_task_missing_delivery() -> None:
    import uuid

    result = tasks.deliver_webhook.run(str(uuid.uuid4()), str(uuid.uuid4()))
    assert result == "missing"
