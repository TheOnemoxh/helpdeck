import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UUIDPk
from app.models.enums import Plan, TicketPriority


def pg_enum(enum_cls: type, name: str) -> Enum:
    return Enum(enum_cls, name=name, values_callable=lambda e: [m.value for m in e])


class Tenant(UUIDPk, Timestamps, Base):
    """A customer organisation. Not under RLS: it holds no customer content and is needed
    to resolve tenants from public entry points (slug at login, Stripe customer id)."""

    __tablename__ = "tenants"

    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    plan: Mapped[Plan] = mapped_column(pg_enum(Plan, "plan"), default=Plan.FREE)
    ticket_seq: Mapped[int] = mapped_column(Integer, default=0)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(64))
    subscription_status: Mapped[str | None] = mapped_column(String(32))
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Creation time of the newest Stripe subscription event applied (Stripe may deliver out of
    # order, so older events are ignored).
    stripe_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Public demo sandboxes are deleted after this moment.
    demo_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SlaPolicy(UUIDPk, Base):
    __tablename__ = "sla_policies"
    __table_args__ = (UniqueConstraint("tenant_id", "priority"),)

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), index=True
    )
    priority: Mapped[TicketPriority] = mapped_column(pg_enum(TicketPriority, "ticket_priority"))
    first_response_minutes: Mapped[int] = mapped_column(Integer)


DEFAULT_SLA_MINUTES: dict[TicketPriority, int] = {
    TicketPriority.URGENT: 60,
    TicketPriority.HIGH: 4 * 60,
    TicketPriority.NORMAL: 24 * 60,
    TicketPriority.LOW: 72 * 60,
}
