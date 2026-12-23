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
from app.core.metrics import WEBHOOK_ATTEMPTS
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


async def ensure_public_destination(url: str) -> str | None:
    """Refuse to call private, loopback or link-local addresses (SSRF protection).

    Active in every environment. Returns the vetted IP address to connect to: the request is
    then pinned to that address, so a DNS answer that changes between the check and the
    connection (DNS rebinding) cannot redirect it to an internal host. Hosts listed in
    HELPDECK_WEBHOOK_ALLOWED_HOSTS (local receivers in development) skip the check and get
    ``None``, meaning "connect normally".
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host:
        raise BlockedDestination("Only http and https URLs with a host are allowed")
    if host in {h.lower() for h in get_settings().webhook_allowed_hosts}:
        return None
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise BlockedDestination(f"{host} is not a reachable public address") from exc
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    for ip in addresses:
        if not ip.is_global:
            raise BlockedDestination(f"{host} is not a reachable public address")
    return str(addresses[0])


def pinned_request(url: str, address: str | None) -> tuple[str, dict[str, str], dict[str, str]]:
    """URL, extra headers and transport extensions that connect to `address` for `url`."""
    if address is None:
        return url, {}, {}
    parsed = urlparse(url)
    host = parsed.hostname or ""
    literal = f"[{address}]" if ":" in address else address
    port = f":{parsed.port}" if parsed.port else ""
    host_header = (f"[{host}]" if ":" in host else host) + port
    url = parsed._replace(netloc=literal + port).geturl()
    return url, {"Host": host_header}, {"sni_hostname": host}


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
        address = await ensure_public_destination(endpoint.url)
        target, pin_headers, extensions = pinned_request(endpoint.url, address)
        response = await client.post(
            target,
            content=body,
            extensions=extensions,
            headers={
                **pin_headers,
                "Content-Type": "application/json",
                "User-Agent": "Helpdeck-Webhooks/1.0",
                "Helpdeck-Event": delivery.event,
                "Helpdeck-Delivery": str(delivery.id),
                "Helpdeck-Signature": sign(endpoint.secret, timestamp, body),
            },
            timeout=get_settings().webhook_timeout,
            follow_redirects=False,
        )
        delivery.response_status = response.status_code
        if 200 <= response.status_code < 300:
            WEBHOOK_ATTEMPTS.labels("succeeded").inc()
            delivery.status = DeliveryStatus.SUCCEEDED
            delivery.last_error = None
            delivery.next_attempt_at = None
            return delivery
        WEBHOOK_ATTEMPTS.labels("http_error").inc()
        delivery.last_error = f"HTTP {response.status_code}"
    except BlockedDestination as exc:
        WEBHOOK_ATTEMPTS.labels("blocked").inc()
        delivery.status = DeliveryStatus.FAILED
        delivery.last_error = str(exc)
        return delivery
    except httpx.HTTPError as exc:
        # Generic messages only: network error details would let a tenant map the hosts and
        # ports reachable from the server.
        WEBHOOK_ATTEMPTS.labels("network_error").inc()
        timed_out = isinstance(exc, httpx.TimeoutException)
        delivery.last_error = "Timed out" if timed_out else "Connection failed"

    if delivery.attempts >= MAX_ATTEMPTS:
        delivery.status = DeliveryStatus.FAILED
        delivery.next_attempt_at = None
    else:
        delivery.next_attempt_at = datetime.now(UTC) + backoff(delivery.attempts)
    return delivery
