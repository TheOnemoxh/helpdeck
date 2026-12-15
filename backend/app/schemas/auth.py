import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.enums import Plan, Role


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int


class RegisterIn(BaseModel):
    company_name: str = Field(min_length=2, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=128)
    tenant_slug: str | None = None


class RefreshIn(BaseModel):
    refresh_token: str


class SwitchTenantIn(BaseModel):
    tenant_id: uuid.UUID


class GithubCallbackIn(BaseModel):
    code: str
    state: str


class AuthorizeUrl(BaseModel):
    url: str


class TenantSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    plan: Plan
    role: Role


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str


class MeOut(BaseModel):
    user: UserOut
    tenant: TenantSummary
    permissions: list[str]
    tenants: list[TenantSummary]
