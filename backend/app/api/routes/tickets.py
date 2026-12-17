import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy import and_, func, or_, select

from app.api.deps import Principal, UoW, client_ip, require
from app.core.config import get_settings
from app.core.permissions import Permission
from app.models import Comment, Ticket
from app.models.enums import TicketPriority, TicketStatus
from app.schemas.common import Page
from app.schemas.tickets import (
    CommentCreate,
    CommentOut,
    TicketCreate,
    TicketOut,
    TicketStats,
    TicketUpdate,
)
from app.services import audit, events, sla
from app.services import tenants as tenant_service
from app.services import tickets as svc
from app.services.pagination import decode_cursor, encode_cursor

TicketNumber = Annotated[int, Path(ge=1, le=2_147_483_647)]

router = APIRouter(prefix="/tickets", tags=["tickets"])

Reader = Annotated[Principal, Depends(require(Permission.TICKET_READ))]
Writer = Annotated[Principal, Depends(require(Permission.TICKET_WRITE))]


@router.get("", response_model=Page[TicketOut])
async def list_tickets(
    uow: UoW,
    _: Reader,
    status_: Annotated[TicketStatus | None, Query(alias="status")] = None,
    priority: TicketPriority | None = None,
    assignee_id: uuid.UUID | Literal["none"] | None = Query(
        default=None, description="A user id, or 'none'"
    ),
    breached: bool | None = None,
    q: str | None = Query(default=None, max_length=200),
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
) -> Page[TicketOut]:
    stmt = select(Ticket)
    if status_ is not None:
        stmt = stmt.where(Ticket.status == status_)
    if priority is not None:
        stmt = stmt.where(Ticket.priority == priority)
    if assignee_id == "none":
        stmt = stmt.where(Ticket.assignee_id.is_(None))
    elif assignee_id:
        stmt = stmt.where(Ticket.assignee_id == assignee_id)
    if breached is not None:
        stmt = stmt.where(Ticket.sla_breached.is_(breached))
    if q:
        stmt = stmt.where(Ticket.search.op("@@")(func.websearch_to_tsquery("simple", q)))
    if cursor:
        created, row_id = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Ticket.created_at < created,
                and_(Ticket.created_at == created, Ticket.id < row_id),
            )
        )
    stmt = stmt.order_by(Ticket.created_at.desc(), Ticket.id.desc()).limit(limit + 1)
    rows = list((await uow.session.scalars(stmt)).all())
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].created_at, rows[-1].id)
    return Page(items=[TicketOut.model_validate(t) for t in rows], next_cursor=next_cursor)


@router.get("/stats", response_model=TicketStats)
async def ticket_stats(uow: UoW, principal: Reader) -> TicketStats:
    session = uow.session
    if get_settings().job_mode == "inline":
        # Without a worker, the dashboard refresh doubles as this tenant's SLA watchdog.
        await sla.check_tenant(uow, principal.tenant_id)
    by_status = dict(
        (await session.execute(select(Ticket.status, func.count()).group_by(Ticket.status))).all()
    )
    active = Ticket.status.in_([TicketStatus.OPEN, TicketStatus.PENDING])
    by_priority = dict(
        (
            await session.execute(
                select(Ticket.priority, func.count()).where(active).group_by(Ticket.priority)
            )
        ).all()
    )
    breached = await session.scalar(
        select(func.count()).select_from(Ticket).where(active, Ticket.sla_breached.is_(True))
    )
    unassigned = await session.scalar(
        select(func.count()).select_from(Ticket).where(active, Ticket.assignee_id.is_(None))
    )
    return TicketStats(
        open=by_status.get(TicketStatus.OPEN, 0),
        pending=by_status.get(TicketStatus.PENDING, 0),
        resolved=by_status.get(TicketStatus.RESOLVED, 0),
        closed=by_status.get(TicketStatus.CLOSED, 0),
        breached_open=breached or 0,
        unassigned_open=unassigned or 0,
        by_priority={p.value: by_priority.get(p, 0) for p in TicketPriority},
        avg_first_response_minutes=await svc.average_first_response_minutes(uow),
    )


@router.post("", response_model=TicketOut, status_code=status.HTTP_201_CREATED)
async def create_ticket(
    body: TicketCreate, uow: UoW, principal: Writer, request: Request
) -> Ticket:
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id)
    await tenant_service.ensure_ticket_quota(uow.session, tenant)
    if body.assignee_id:
        await svc.validate_assignee(uow, body.assignee_id)
    created = svc.now()
    ticket = Ticket(
        tenant_id=principal.tenant_id,
        number=await svc.next_number(uow, principal.tenant_id),
        subject=body.subject,
        description=body.description,
        requester_email=body.requester_email.lower(),
        priority=body.priority,
        assignee_id=body.assignee_id,
        created_at=created,
        updated_at=created,
        sla_due_at=await svc.sla_due(uow, created, body.priority),
    )
    uow.session.add(ticket)
    await uow.session.flush()
    await uow.session.refresh(ticket)
    audit.record(
        uow,
        principal,
        "ticket.created",
        target_type="ticket",
        target_id=ticket.number,
        ip=client_ip(request),
    )
    await events.emit(uow, principal.tenant_id, "ticket.created", svc.to_event(ticket))
    return ticket


@router.get("/{number}", response_model=TicketOut)
async def get_ticket(number: TicketNumber, uow: UoW, _: Reader) -> Ticket:
    return await svc.get_by_number(uow, number)


@router.patch("/{number}", response_model=TicketOut)
async def update_ticket(
    number: TicketNumber, body: TicketUpdate, uow: UoW, principal: Writer, request: Request
) -> Ticket:
    ticket = await svc.get_by_number(uow, number, lock=True)
    changes = body.model_dump(exclude_unset=True)
    if "status" in changes and changes["status"] is not None:
        new_status = TicketStatus(changes["status"])
        svc.check_transition(ticket.status, new_status)
        if new_status in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
            ticket.resolved_at = ticket.resolved_at or svc.now()
        elif new_status is TicketStatus.OPEN:
            ticket.resolved_at = None
    if changes.get("assignee_id"):
        await svc.validate_assignee(uow, changes["assignee_id"])
    if "priority" in changes and changes["priority"] and ticket.first_response_at is None:
        ticket.sla_due_at = await svc.sla_due(uow, ticket.created_at, changes["priority"])
    before = {k: getattr(ticket, k) for k in changes}
    for field, value in changes.items():
        if value is not None or field == "assignee_id":
            setattr(ticket, field, value)
    await uow.session.flush()
    await uow.session.refresh(ticket)
    diff = {
        k: {"from": str(before[k]) if before[k] is not None else None, "to": str(v) if v else v}
        for k, v in changes.items()
        if before[k] != v
    }
    if diff:
        audit.record(
            uow,
            principal,
            "ticket.updated",
            target_type="ticket",
            target_id=number,
            data=diff,
            ip=client_ip(request),
        )
        await events.emit(
            uow,
            principal.tenant_id,
            "ticket.updated",
            {"ticket": svc.to_event(ticket), "changes": diff},
        )
    return ticket


@router.delete("/{number}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ticket(
    number: TicketNumber,
    uow: UoW,
    principal: Annotated[Principal, Depends(require(Permission.TICKET_DELETE))],
    request: Request,
) -> Response:
    ticket = await svc.get_by_number(uow, number)
    await uow.session.delete(ticket)
    audit.record(
        uow,
        principal,
        "ticket.deleted",
        target_type="ticket",
        target_id=number,
        ip=client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{number}/comments", response_model=list[CommentOut])
async def list_comments(number: TicketNumber, uow: UoW, principal: Reader) -> list[Comment]:
    ticket = await svc.get_by_number(uow, number)
    stmt = select(Comment).where(Comment.ticket_id == ticket.id).order_by(Comment.created_at)
    if not principal.can(Permission.COMMENT_INTERNAL):
        stmt = stmt.where(Comment.internal.is_(False))
    return list((await uow.session.scalars(stmt)).all())


@router.post("/{number}/comments", response_model=CommentOut, status_code=status.HTTP_201_CREATED)
async def add_comment(
    number: TicketNumber, body: CommentCreate, uow: UoW, principal: Writer, request: Request
) -> Comment:
    ticket = await svc.get_by_number(uow, number, lock=True)
    comment = Comment(
        tenant_id=principal.tenant_id,
        ticket_id=ticket.id,
        author_id=principal.user_id,
        body=body.body,
        internal=body.internal,
    )
    uow.session.add(comment)
    # The first public reply from the team stops the SLA clock.
    if not body.internal and ticket.first_response_at is None:
        ticket.first_response_at = svc.now()
        if ticket.sla_due_at and ticket.first_response_at > ticket.sla_due_at:
            ticket.sla_breached = True
    if ticket.status is TicketStatus.OPEN and not body.internal:
        ticket.status = TicketStatus.PENDING
    await uow.session.flush()
    await uow.session.refresh(comment)
    audit.record(
        uow,
        principal,
        "ticket.commented",
        target_type="ticket",
        target_id=number,
        data={"internal": body.internal},
        ip=client_ip(request),
    )
    if not body.internal:
        await events.emit(
            uow,
            principal.tenant_id,
            "ticket.commented",
            {
                "ticket_number": number,
                "comment": CommentOut.model_validate(comment).model_dump(mode="json"),
            },
        )
    return comment
