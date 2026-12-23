"""SLA watchdog: flags tickets whose first-response deadline passed without a reply."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.metrics import SLA_BREACHES
from app.core.permissions import ROLE_RANK
from app.db.session import UnitOfWork, set_tenant
from app.models import Membership, Ticket, User
from app.models.enums import Role, TicketStatus
from app.services import email, events
from app.services.tickets import to_event


async def check_tenant(uow: UnitOfWork, tenant_id: uuid.UUID) -> int:
    session = uow.session
    await set_tenant(session, tenant_id)
    overdue = (
        await session.scalars(
            select(Ticket)
            .where(
                Ticket.first_response_at.is_(None),
                Ticket.sla_breached.is_(False),
                Ticket.sla_due_at < datetime.now(UTC),
                Ticket.status.in_([TicketStatus.OPEN, TicketStatus.PENDING]),
            )
            .with_for_update(skip_locked=True)
        )
    ).all()
    if not overdue:
        return 0
    recipients = (
        await session.scalars(
            select(User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.role.in_([Role.OWNER, Role.ADMIN]))
        )
    ).all()
    SLA_BREACHES.inc(len(overdue))
    for ticket in overdue:
        ticket.sla_breached = True
        await events.emit(uow, tenant_id, "ticket.sla_breached", to_event(ticket))
        assignee_email = await _assignee_email(session, ticket)
        notify = [assignee_email] if assignee_email else list(recipients)
        for to in notify:
            email.send_after_commit(
                uow,
                to,
                f"SLA breached: ticket #{ticket.number}",
                f"Ticket #{ticket.number} '{ticket.subject}' ({ticket.priority.value}) has had no "
                f"first response since {ticket.sla_due_at:%Y-%m-%d %H:%M} UTC.",
            )
    return len(overdue)


async def _assignee_email(session: AsyncSession, ticket: Ticket) -> str | None:
    """The assignee's address, only while they are still an agent (or above) here.

    The membership join runs under this tenant's RLS context, so a person removed from the
    workspace (or demoted to viewer) stops receiving ticket details; admins get the alert.
    """
    if ticket.assignee_id is None:
        return None
    row = (
        await session.execute(
            select(User.email, Membership.role)
            .join(Membership, Membership.user_id == User.id)
            .where(User.id == ticket.assignee_id, User.is_active.is_(True))
        )
    ).first()
    if row is None or ROLE_RANK[row.role] < ROLE_RANK[Role.AGENT]:
        return None
    return str(row.email)


async def check_all(maker: async_sessionmaker[AsyncSession]) -> int:
    """Visits only tenants that have overdue tickets, each in its own RLS context."""
    async with maker() as session:
        tenant_ids = (
            await session.scalars(text("SELECT * FROM tenants_with_overdue_tickets()"))
        ).all()
    total = 0
    for tenant_id in tenant_ids:
        async with maker() as session:
            uow = UnitOfWork(session)
            async with session.begin():
                total += await check_tenant(uow, tenant_id)
            await uow.run_after_commit()
    return total
