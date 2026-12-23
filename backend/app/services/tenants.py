import re
import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, PlanLimitReached
from app.core.plans import PLAN_LIMITS
from app.db.session import set_tenant
from app.models import Membership, SlaPolicy, Tenant, Ticket, User
from app.models.enums import Role
from app.models.tenant import DEFAULT_SLA_MINUTES


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:40] or "workspace"


async def create_tenant(session: AsyncSession, name: str, owner: User) -> Tenant:
    base = slugify(name)
    slug = base
    while await session.scalar(select(Tenant.id).where(Tenant.slug == slug)):
        slug = f"{base}-{secrets.token_hex(3)}"
    tenant = Tenant(id=uuid.uuid4(), name=name, slug=slug)
    session.add(tenant)
    await session.flush()
    await set_tenant(session, tenant.id)
    session.add(Membership(tenant_id=tenant.id, user_id=owner.id, role=Role.OWNER))
    for priority, minutes in DEFAULT_SLA_MINUTES.items():
        session.add(
            SlaPolicy(tenant_id=tenant.id, priority=priority, first_response_minutes=minutes)
        )
    await session.flush()
    return tenant


async def memberships_of(session: AsyncSession, user_id: uuid.UUID) -> list[tuple[uuid.UUID, Role]]:
    rows = await session.execute(text("SELECT * FROM user_memberships(:u)"), {"u": user_id})
    return [(row.tenant_id, Role(row.role)) for row in rows]


async def get_tenant(session: AsyncSession, tenant_id: uuid.UUID, *, lock: bool = False) -> Tenant:
    """The tenant row. With ``lock``, holds it FOR UPDATE until commit: quota checks and
    owner changes take this lock first, so concurrent requests cannot both pass a count."""
    tenant = await session.get(Tenant, tenant_id, with_for_update=lock, populate_existing=lock)
    if tenant is None:
        raise NotFound("Workspace not found")
    return tenant


async def ensure_seat_available(session: AsyncSession, tenant: Tenant, pending: int = 0) -> None:
    seats = await session.scalar(select(func.count()).select_from(Membership))
    if (seats or 0) + pending >= PLAN_LIMITS[tenant.plan].seats:
        raise PlanLimitReached(
            f"The {tenant.plan.value} plan allows {PLAN_LIMITS[tenant.plan].seats} members. "
            "Upgrade to add more."
        )


async def ensure_ticket_quota(session: AsyncSession, tenant: Tenant) -> None:
    limit = PLAN_LIMITS[tenant.plan].tickets_per_month
    if limit is None:
        return
    month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    used = await session.scalar(
        select(func.count()).select_from(Ticket).where(Ticket.created_at >= month_start)
    )
    if (used or 0) >= limit:
        raise PlanLimitReached(
            f"The {tenant.plan.value} plan allows {limit} tickets per month. Upgrade to add more."
        )
