import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app.core.errors import AppError, NotFound
from app.core.permissions import ROLE_RANK
from app.db.session import UnitOfWork
from app.models import Membership, SlaPolicy, Tenant, Ticket
from app.models.enums import Role, TicketPriority, TicketStatus
from app.schemas.tickets import TicketOut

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
    assert number is not None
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


async def average_first_response_minutes(uow: UnitOfWork) -> float | None:
    seconds = await uow.session.scalar(
        select(func.avg(func.extract("epoch", Ticket.first_response_at - Ticket.created_at))).where(
            Ticket.first_response_at.is_not(None)
        )
    )
    return round(float(seconds) / 60, 1) if seconds is not None else None


def now() -> datetime:
    return datetime.now(UTC)
