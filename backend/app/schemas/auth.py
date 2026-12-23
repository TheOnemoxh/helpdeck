import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models import User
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
    code: str = Field(max_length=512)
    state: str = Field(max_length=128)
    # Held in the sessionStorage of the browser that started the login (login CSRF defence).
    browser_key: str = Field(max_length=128)


class AuthorizeUrl(BaseModel):
    url: str
    browser_key: str


class TokenIn(BaseModel):
    token: str = Field(max_length=256)


class ForgotPasswordIn(BaseModel):
    email: EmailStr


class ResetPasswordIn(BaseModel):
    token: str = Field(max_length=256)
    password: str = Field(min_length=10, max_length=128)


class ProfileUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    current_password: str | None = Field(default=None, max_length=128)
    new_password: str | None = Field(default=None, min_length=10, max_length=128)


class DeleteAccountIn(BaseModel):
    password: str | None = Field(default=None, max_length=128)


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
    email_verified: bool = False
    has_password: bool = False
    is_demo: bool = False

    @classmethod
    def of(cls, user: "User") -> "UserOut":
        return cls(
            id=user.id,
            email=user.email,
            name=user.name,
            email_verified=user.email_verified_at is not None,
            has_password=user.password_hash is not None,
            is_demo=user.demo_expires_at is not None,
        )


class MeOut(BaseModel):
    user: UserOut
    tenant: TenantSummary
    permissions: list[str]
    tenants: list[TenantSummary]
