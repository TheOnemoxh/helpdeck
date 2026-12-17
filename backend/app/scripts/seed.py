"""Creates a demo workspace with a realistic queue. Run: python -m app.scripts.seed

With demo mode on, the scheduled job calls `reset_demo()` daily so the public demo account
always starts from the same state, whatever visitors changed.
"""

import asyncio
import random
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.security import hash_password
from app.db.session import get_engine, unit_of_work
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


async def reset_demo(maker: async_sessionmaker[AsyncSession] | None = None) -> None:
    """Deletes the seeded workspace and demo users (everything cascades), then seeds again."""
    async with unit_of_work(maker) as uow:
        await uow.session.execute(delete(Tenant).where(Tenant.slug == DEMO_SLUG))
        await uow.session.execute(delete(User).where(User.email.like(f"%@{DOMAIN}")))
    await seed(maker)


async def seed(maker: async_sessionmaker[AsyncSession] | None = None) -> bool:
    """Returns False if the demo workspace already exists."""
    rng = random.Random(7)  # noqa: S311  (deterministic demo data, not security)
    async with unit_of_work(maker) as uow:
        session = uow.session
        if await session.scalar(select(User.id).where(User.email == f"demo@{DOMAIN}")):
            return False
        owner = User(
            email=f"demo@{DOMAIN}", name="Alex Rivera", password_hash=hash_password(DEMO_PASSWORD)
        )
        session.add(owner)
        await session.flush()
        tenant = await create_tenant(session, "Northwind Outfitters", owner)
        tenant.plan = Plan.PRO
        tenant.subscription_status = "active"

        agents = [owner]
        for name, handle, role in TEAM:
            user = User(
                email=f"{handle}@{DOMAIN}", name=name, password_hash=hash_password(DEMO_PASSWORD)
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
    return True


async def main() -> None:
    created = await seed()
    await get_engine().dispose()
    if created:
        print(f"Demo workspace ready. Sign in as demo@{DOMAIN} / {DEMO_PASSWORD}")
    else:
        print("Demo workspace already exists.")


if __name__ == "__main__":
    asyncio.run(main())
