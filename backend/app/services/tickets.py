import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app.core.errors import AppError, NotFound
from app.core.permissions import ROLE_RANK
from app.db.session import UnitOfWork
from app.models import Comment, Membership, SlaPolicy, Tenant, Ticket
from app.models.enums import Role, TicketPriority, TicketStatus
from app.schemas.tickets import CommentOut, TicketOut
from app.services import events

ALLOWED_TRANSITIONS: dict[TicketStatus, set[TicketStatus]] = {
    TicketStatus.OPEN: {TicketStatus.PENDING, TicketStatus.RESOLVED, TicketStatus.CLOSED},
    TicketStatus.PENDING: {TicketStatus.OPEN, TicketStatus.RESOLVED, TicketStatus.CLOSED},
    TicketStatus.RESOLVED: {TicketStatus.OPEN, TicketStatus.CLOSED},
    TicketStatus.CLOSED: {TicketStatus.OPEN},
}


def check_transition(current: TicketStatus, new: TicketStatus) -> None:
    if new != current and new not in ALLOWED_TRANSITIONS[current]:
        raise AppError(
            f"Cannot move a ticket from {current.value} to {new.value}", code="invalid_transition"
        )


async def next_number(uow: UnitOfWork, tenant_id: uuid.UUID) -> int:
    # The row lock on the tenant serialises concurrent inserts, so numbers never collide.
    number = await uow.session.scalar(
        update(Tenant)
        .where(Tenant.id == tenant_id)
        .values(ticket_seq=Tenant.ticket_seq + 1)
        .returning(Tenant.ticket_seq)
    )
    if number is None:
        raise NotFound("Workspace not found")
    return int(number)


async def sla_due(
    uow: UnitOfWork, created_at: datetime, priority: TicketPriority
) -> datetime | None:
    minutes = await uow.session.scalar(
        select(SlaPolicy.first_response_minutes).where(SlaPolicy.priority == priority)
    )
    return created_at + timedelta(minutes=minutes) if minutes else None


async def validate_assignee(uow: UnitOfWork, user_id: uuid.UUID) -> None:
    role = await uow.session.scalar(select(Membership.role).where(Membership.user_id == user_id))
    if role is None or ROLE_RANK[role] < ROLE_RANK[Role.AGENT]:
        raise AppError("Assignee must be an agent, admin or owner of this workspace")


async def get_by_number(uow: UnitOfWork, number: int, *, lock: bool = False) -> Ticket:
    stmt = select(Ticket).where(Ticket.number == number)
    if lock:
        stmt = stmt.with_for_update()
    ticket = await uow.session.scalar(stmt)
    if ticket is None:
        raise NotFound(f"Ticket #{number} not found")
    return ticket


def to_event(ticket: Ticket) -> dict[str, object]:
    return TicketOut.model_validate(ticket).model_dump(mode="json")


STATS_WINDOW_DAYS = 30


async def average_first_response_minutes(uow: UnitOfWork, since: datetime) -> float | None:
    seconds = await uow.session.scalar(
        select(func.avg(func.extract("epoch", Ticket.first_response_at - Ticket.created_at))).where(
            Ticket.first_response_at.is_not(None), Ticket.created_at >= since
        )
    )
    return round(float(seconds) / 60, 1) if seconds is not None else None


async def add_comment(
    uow: UnitOfWork,
    ticket: Ticket,
    *,
    body: str,
    internal: bool,
    author_type: str,
    author_id: uuid.UUID | None = None,
) -> Comment:
    """Adds a comment and applies what it means for the ticket.

    - A public reply from a team member stops the SLA clock and waits on the requester.
    - A message from the requester reopens the ticket.
    - Integration notes change neither.
    """
    comment = Comment(
        tenant_id=ticket.tenant_id,
        ticket_id=ticket.id,
        author_id=author_id,
        author_type=author_type,
        body=body,
        internal=internal,
    )
    uow.session.add(comment)
    if author_type == "agent" and not internal:
        if ticket.first_response_at is None:
            ticket.first_response_at = now()
            if ticket.sla_due_at and ticket.first_response_at > ticket.sla_due_at:
                ticket.sla_breached = True
        if ticket.status is TicketStatus.OPEN:
            ticket.status = TicketStatus.PENDING
    elif author_type == "requester" and ticket.status is not TicketStatus.OPEN:
        ticket.status = TicketStatus.OPEN
        ticket.resolved_at = None
    await uow.session.flush()
    await uow.session.refresh(comment)
    if not internal:
        await events.emit(
            uow,
            ticket.tenant_id,
            "ticket.commented",
            {
                "ticket_number": ticket.number,
                "comment": CommentOut.model_validate(comment).model_dump(mode="json"),
            },
        )
    return comment


def now() -> datetime:
    return datetime.now(UTC)
