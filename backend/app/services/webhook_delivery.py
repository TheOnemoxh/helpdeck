"""Delivering one webhook: SSRF guard, HMAC signature, outcome bookkeeping.

Kept free of Celery so it can be tested directly with an HTTP mock.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
import time
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import set_tenant
from app.models import WebhookDelivery, WebhookEndpoint
from app.models.enums import DeliveryStatus

MAX_ATTEMPTS = 6
BACKOFF_SECONDS = (10, 60, 300, 1800, 7200)


class BlockedDestination(Exception):
    pass


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"t={timestamp},v1={mac.hexdigest()}"


async def ensure_public_destination(url: str) -> None:
    """Refuse to call private, loopback or link-local addresses (SSRF protection)."""
    if get_settings().environment != "production":
        return
    host = urlparse(url).hostname or ""
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise BlockedDestination(f"{host} resolves to a non-public address")


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=BACKOFF_SECONDS[min(attempts - 1, len(BACKOFF_SECONDS) - 1)])


async def deliver(
    session: AsyncSession, tenant_id: uuid.UUID, delivery_id: uuid.UUID, client: httpx.AsyncClient
) -> WebhookDelivery | None:
    """Returns the delivery after one attempt; the caller schedules a retry if still pending."""
    await set_tenant(session, tenant_id)
    delivery = await session.get(WebhookDelivery, delivery_id, with_for_update=True)
    if delivery is None or delivery.status is not DeliveryStatus.PENDING:
        return delivery
    endpoint = await session.get(WebhookEndpoint, delivery.endpoint_id)
    if endpoint is None or not endpoint.active:
        delivery.status = DeliveryStatus.FAILED
        delivery.last_error = "Endpoint deleted or disabled"
        return delivery

    body = json.dumps(delivery.payload, separators=(",", ":")).encode()
    timestamp = int(time.time())
    delivery.attempts += 1
    try:
        await ensure_public_destination(endpoint.url)
        response = await client.post(
            endpoint.url,
            content=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Helpdeck-Webhooks/1.0",
                "Helpdeck-Event": delivery.event,
                "Helpdeck-Delivery": str(delivery.id),
                "Helpdeck-Signature": sign(endpoint.secret, timestamp, body),
            },
            timeout=10,
        )
        delivery.response_status = response.status_code
        if 200 <= response.status_code < 300:
            delivery.status = DeliveryStatus.SUCCEEDED
            delivery.last_error = None
            delivery.next_attempt_at = None
            return delivery
        delivery.last_error = f"HTTP {response.status_code}"
    except BlockedDestination as exc:
        delivery.status = DeliveryStatus.FAILED
        delivery.last_error = str(exc)
        return delivery
    except httpx.HTTPError as exc:
        delivery.last_error = f"{type(exc).__name__}: {exc}"[:500]

    if delivery.attempts >= MAX_ATTEMPTS:
        delivery.status = DeliveryStatus.FAILED
        delivery.next_attempt_at = None
    else:
        delivery.next_attempt_at = datetime.now(UTC) + backoff(delivery.attempts)
    return delivery
