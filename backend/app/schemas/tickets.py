import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.enums import TicketPriority, TicketStatus


class TicketCreate(BaseModel):
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=20_000)
    requester_email: EmailStr
    priority: TicketPriority = TicketPriority.NORMAL
    assignee_id: uuid.UUID | None = None


class TicketUpdate(BaseModel):
    subject: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=20_000)
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assignee_id: uuid.UUID | None = None


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: int
    subject: str
    description: str
    requester_email: str
    status: TicketStatus
    priority: TicketPriority
    assignee_id: uuid.UUID | None
    sla_due_at: datetime | None
    first_response_at: datetime | None
    sla_breached: bool
    resolved_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=20_000)
    internal: bool = False
    # Integrations that relay the customer's own message (chat widget, form) set this, so the
    # message does not count as the team's first response.
    from_requester: bool = False


class CommentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    author_id: uuid.UUID | None
    author_type: str
    body: str
    internal: bool
    created_at: datetime


class TicketStats(BaseModel):
    open: int
    pending: int
    resolved: int
    closed: int
    breached_open: int
    unassigned_open: int
    by_priority: dict[str, int]
    avg_first_response_minutes: float | None
    avg_window_days: int = 30
