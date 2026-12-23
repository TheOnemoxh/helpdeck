"""Inbound e-mail: the provider's webhook (Postmark, Mailgun, SendGrid Inbound Parse, a small
relay) posts each message here as JSON, signed like Helpdeck's own webhooks:

    Helpdeck-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">

with HELPDECK_INBOUND_EMAIL_SECRET. Answers to a ticket's Reply-To address become comments
from the requester; mail to a workspace's address opens a ticket.
"""

import hashlib
import hmac
import time
from typing import Annotated

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel, EmailStr, Field, ValidationError

from app.api.deps import UoW
from app.core.config import get_settings
from app.core.errors import AppError, NotFound, Unauthorized
from app.core.metrics import TICKETS_CREATED
from app.core.rate_limit import hit
from app.db.session import set_tenant
from app.models import Tenant, Ticket
from app.models.enums import TicketPriority
from app.services import events, mail_channel
from app.services import tenants as tenant_service
from app.services import tickets as svc

router = APIRouter(prefix="/inbound", tags=["inbound"], include_in_schema=False)

SIGNATURE_TOLERANCE_SECONDS = 300


class InboundEmail(BaseModel):
    sender: EmailStr = Field(alias="from")
    to: list[str] = Field(min_length=1, max_length=50)
    subject: str = Field(default="", max_length=500)
    text: str = Field(default="", max_length=50_000)


def _verify(secret: str, header: str, body: bytes) -> None:
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp = int(parts["t"])
        received = parts["v1"]
    except (KeyError, ValueError) as exc:
        raise Unauthorized("Malformed signature") from exc
    if abs(time.time() - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        raise Unauthorized("Signature expired")
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    if not hmac.compare_digest(expected.hexdigest(), received):
        raise Unauthorized("Invalid signature")


@router.post("/email")
async def receive_email(
    request: Request,
    uow: UoW,
    signature: Annotated[str | None, Header(alias="Helpdeck-Signature")] = None,
) -> dict[str, str | int]:
    settings = get_settings()
    if not settings.inbound_email_enabled:
        raise NotFound("Not found")
    raw = await request.body()
    _verify(settings.inbound_email_secret.get_secret_value(), signature or "", raw)
    try:
        message = InboundEmail.model_validate_json(raw)
    except ValidationError as exc:
        raise AppError("Unreadable e-mail payload", code="invalid_payload") from exc
    sender = message.sender.lower()
    await hit(f"inbound:{sender}", 20)

    destination = next(
        (d for d in (mail_channel.parse(a) for a in message.to) if d is not None), None
    )
    if destination is None:
        return {"status": "ignored", "reason": "unknown_address"}
    session = uow.session
    await set_tenant(session, destination.tenant_id)
    text = mail_channel.strip_quoted_reply(message.text)[:20_000] or "(empty message)"

    if destination.ticket_number is not None:
        ticket = await svc.get_by_number(uow, destination.ticket_number, lock=True)
        # The address only ever goes to the requester; mail from anyone else is not theirs.
        if sender != ticket.requester_email:
            return {"status": "ignored", "reason": "sender_mismatch"}
        await svc.add_comment(uow, ticket, body=text, internal=False, author_type="requester")
        return {"status": "comment_added", "ticket": ticket.number}

    tenant: Tenant = await tenant_service.get_tenant(session, destination.tenant_id, lock=True)
    await tenant_service.ensure_ticket_quota(session, tenant)
    created = svc.now()
    subject = message.subject.strip()[:200] or "(no subject)"
    ticket = Ticket(
        tenant_id=tenant.id,
        number=await svc.next_number(uow, tenant.id),
        subject=subject if len(subject) >= 3 else f"{subject} (e-mail)",
        description=text,
        requester_email=sender,
        priority=TicketPriority.NORMAL,
        created_at=created,
        updated_at=created,
        sla_due_at=await svc.sla_due(uow, created, TicketPriority.NORMAL),
    )
    session.add(ticket)
    await session.flush()
    await session.refresh(ticket)
    await events.emit(uow, tenant.id, "ticket.created", svc.to_event(ticket))
    TICKETS_CREATED.labels("email").inc()
    return {"status": "ticket_created", "ticket": ticket.number}
