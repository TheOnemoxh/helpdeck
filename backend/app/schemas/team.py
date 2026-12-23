import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.enums import Plan, Role, TicketPriority


class MemberOut(BaseModel):
    user_id: uuid.UUID
    name: str
    email: str
    role: Role
    joined_at: datetime


class MemberUpdate(BaseModel):
    role: Role


class InvitationCreate(BaseModel):
    email: EmailStr
    role: Role = Role.AGENT


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    role: Role
    expires_at: datetime
    accepted_at: datetime | None
    created_at: datetime
    # Only returned by the public demo, which sends no real e-mail.
    invite_url: str | None = None


class InvitationPreview(BaseModel):
    tenant_name: str
    email: str
    role: Role
    account_exists: bool
    account_has_password: bool = True


class InvitationAccept(BaseModel):
    token: str
    name: str | None = Field(default=None, max_length=120)
    # Required for a new account or an existing one with a password; omitted by accounts
    # that only use GitHub, which accept while signed in instead.
    password: str | None = Field(default=None, min_length=10, max_length=128)


class TenantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    plan: Plan
    subscription_status: str | None
    current_period_end: datetime | None
    created_at: datetime
    # Where customers can e-mail to open tickets (when inbound e-mail is configured).
    inbound_address: str | None = None
    demo_expires_at: datetime | None = None


class TenantUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=120)


class TenantDelete(BaseModel):
    confirm_name: str = Field(max_length=120)


class SlaPolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    priority: TicketPriority
    first_response_minutes: int


class SlaPolicyIn(BaseModel):
    priority: TicketPriority
    first_response_minutes: int = Field(ge=5, le=60 * 24 * 30)


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    role: Role = Role.AGENT


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    prefix: str
    role: Role
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    key: str


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    actor_api_key_id: uuid.UUID | None
    action: str
    target_type: str | None
    target_id: str | None
    data: dict[str, object]
    created_at: datetime
