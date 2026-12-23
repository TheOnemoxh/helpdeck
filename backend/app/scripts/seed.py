"""Demo data: a realistic support queue for "Northwind Outfitters".

- ``python -m app.scripts.seed`` creates a local demo workspace with password logins.
- The public demo (``demo_mode``) never shares one account: every visitor gets a private
  sandbox copy (see ``create_sandbox``) that is deleted a couple of hours later.
"""

import asyncio
import random
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.session import UnitOfWork, get_engine, unit_of_work
from app.models import Comment, Membership, SlaPolicy, Tenant, Ticket, User
from app.models.enums import Plan, Role, TicketPriority, TicketStatus
from app.services.tenants import create_tenant

DEMO_PASSWORD = "helpdeck-demo-2026"  # noqa: S105  (public demo account)
DOMAIN = "northwind-demo.com"
DEMO_SLUG = "northwind-outfitters"  # slugs are immutable, so this always names the seeded tenant

TEAM = [
    ("Ana Restrepo", "ana", Role.ADMIN),
    ("Mateo Gómez", "mateo", Role.AGENT),
    ("Laura Pineda", "laura", Role.AGENT),
    ("Diego Herrera", "diego", Role.VIEWER),
]

SUBJECTS = [
    ("Checkout fails with card ending 4242", TicketPriority.URGENT),
    ("Order #10432 arrived damaged", TicketPriority.HIGH),
    ("Cannot reset my password", TicketPriority.HIGH),
    ("Export to CSV skips the last row", TicketPriority.NORMAL),
    ("How do I add a second shipping address?", TicketPriority.LOW),
    ("Invoice shows the wrong tax ID", TicketPriority.NORMAL),
    ("Discount code SUMMER25 not applied", TicketPriority.HIGH),
    ("Tracking number does not work", TicketPriority.NORMAL),
    ("Request to delete my account and data", TicketPriority.NORMAL),
    ("Wrong size delivered, need exchange", TicketPriority.NORMAL),
    ("Mobile app crashes when opening cart", TicketPriority.URGENT),
    ("Charged twice for the same order", TicketPriority.URGENT),
    ("Gift card balance missing", TicketPriority.HIGH),
    ("Can I change my delivery date?", TicketPriority.LOW),
    ("Newsletter keeps arriving after unsubscribing", TicketPriority.LOW),
    ("Product page shows out of stock but cart allows it", TicketPriority.NORMAL),
    ("Refund not received after 10 days", TicketPriority.HIGH),
    ("Two-factor code never arrives", TicketPriority.HIGH),
    ("Bulk order quote for 200 jackets", TicketPriority.NORMAL),
    ("Address autocomplete picks the wrong city", TicketPriority.LOW),
    ("Order stuck in processing since Monday", TicketPriority.HIGH),
    ("Size guide link is broken", TicketPriority.LOW),
]

CUSTOMERS = ["camila.r", "jorge.p", "valentina", "andres.m", "sofia.l", "felipe", "daniela.c"]


async def remove_shared_demo(maker: async_sessionmaker[AsyncSession] | None = None) -> None:
    """Deletes the old shared demo workspace and its accounts, if present (everything cascades)."""
    async with unit_of_work(maker) as uow:
        # Sandboxes reuse the name (and the first one, the slug), so match only the old one.
        await uow.session.execute(
            delete(Tenant).where(Tenant.slug == DEMO_SLUG, Tenant.demo_expires_at.is_(None))
        )
        await uow.session.execute(
            delete(User).where(User.email.like(f"%@{DOMAIN}"), User.demo_expires_at.is_(None))
        )


async def purge_expired_sandboxes(session: AsyncSession, limit: int = 50) -> int:
    """Deletes sandboxes (and their visitor accounts) whose time is up."""
    now = datetime.now(UTC)
    expired = (
        await session.scalars(select(Tenant.id).where(Tenant.demo_expires_at < now).limit(limit))
    ).all()
    if expired:
        await session.execute(delete(Tenant).where(Tenant.id.in_(expired)))
    await session.execute(delete(User).where(User.demo_expires_at < now))
    return len(expired)


async def create_sandbox(uow: UnitOfWork) -> tuple[User, Tenant]:
    """A private copy of the demo workspace for one visitor, signed in as its owner.

    Accounts have no password (nobody can sign in to them later) and unique addresses on the
    reserved demo domain; everything is deleted when ``demo_expires_at`` passes.
    """
    session = uow.session
    expires = datetime.now(UTC) + timedelta(hours=get_settings().demo_sandbox_hours)
    tag = secrets.token_hex(4)
    owner = User(
        email=f"visitor-{tag}@{DOMAIN}",
        name="Alex Rivera",
        demo_expires_at=expires,
        email_verified_at=datetime.now(UTC),
    )
    session.add(owner)
    await session.flush()
    tenant = await _populate(
        session, owner, lambda handle: f"{handle}-{tag}@{DOMAIN}", None, expires=expires
    )
    tenant.demo_expires_at = expires
    return owner, tenant


async def seed(maker: async_sessionmaker[AsyncSession] | None = None) -> bool:
    """Local demo workspace with password logins. Returns False if it already exists."""
    async with unit_of_work(maker) as uow:
        session = uow.session
        if await session.scalar(select(User.id).where(User.email == f"demo@{DOMAIN}")):
            return False
        owner = User(
            email=f"demo@{DOMAIN}",
            name="Alex Rivera",
            password_hash=hash_password(DEMO_PASSWORD),
            email_verified_at=datetime.now(UTC),
        )
        session.add(owner)
        await session.flush()
        await _populate(
            session, owner, lambda handle: f"{handle}@{DOMAIN}", hash_password(DEMO_PASSWORD)
        )
    return True


async def _populate(
    session: AsyncSession,
    owner: User,
    address: Callable[[str], str],
    password_hash: str | None,
    *,
    expires: datetime | None = None,
) -> Tenant:
    rng = random.Random(7)  # noqa: S311  (deterministic demo data, not security)
    tenant = await create_tenant(session, "Northwind Outfitters", owner)
    tenant.plan = Plan.PRO
    tenant.subscription_status = "active"

    agents = [owner]
    for name, handle, role in TEAM:
        user = User(
            email=address(handle),
            name=name,
            password_hash=password_hash,
            demo_expires_at=expires,
        )
        session.add(user)
        await session.flush()
        session.add(Membership(tenant_id=tenant.id, user_id=user.id, role=role))
        if role is not Role.VIEWER:
            agents.append(user)

    sla = {
        p.priority: p.first_response_minutes
        for p in (await session.scalars(select(SlaPolicy))).all()
    }
    now = datetime.now(UTC)
    for number, (subject, priority) in enumerate(SUBJECTS, start=1):
        age = timedelta(minutes=rng.randint(10, 60 * 24 * 4))
        created = now - age
        due = created + timedelta(minutes=sla[priority])
        answered = rng.random() < 0.5
        first_response = created + timedelta(minutes=rng.randint(5, int(sla[priority] * 1.3)))
        if first_response > now:
            answered = False
        status = TicketStatus.OPEN
        if answered:
            status = rng.choice(
                [
                    TicketStatus.PENDING,
                    TicketStatus.RESOLVED,
                    TicketStatus.CLOSED,
                    TicketStatus.OPEN,
                ]
            )
        assignee = rng.choice([*agents, None])
        ticket = Ticket(
            tenant_id=tenant.id,
            number=number,
            subject=subject,
            description=f"Hi, {subject.lower()}. Could you help me with this? Thanks.",
            requester_email=f"{rng.choice(CUSTOMERS)}@example.com",
            priority=priority,
            status=status,
            assignee_id=assignee.id if assignee else None,
            created_at=created,
            updated_at=created,
            sla_due_at=due,
            first_response_at=first_response if answered else None,
            sla_breached=(answered and first_response > due) or (not answered and now > due),
            resolved_at=first_response
            if status in (TicketStatus.RESOLVED, TicketStatus.CLOSED)
            else None,
        )
        session.add(ticket)
        await session.flush()
        if answered:
            session.add(
                Comment(
                    tenant_id=tenant.id,
                    ticket_id=ticket.id,
                    author_id=(assignee or owner).id,
                    body="Thanks for writing in. I am looking into it and will update you.",
                    created_at=first_response,
                    updated_at=first_response,
                )
            )
    tenant.ticket_seq = len(SUBJECTS)
    return tenant


async def main() -> None:
    created = await seed()
    await get_engine().dispose()
    if created:
        print(f"Demo workspace ready. Sign in as demo@{DOMAIN} / {DEMO_PASSWORD}")
    else:
        print("Demo workspace already exists.")


if __name__ == "__main__":
    asyncio.run(main())
