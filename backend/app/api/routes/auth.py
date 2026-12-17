import base64
import hashlib
import secrets
import uuid
from typing import Annotated
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select

from app.api.deps import CurrentPrincipal, UoW, client_ip, require_user
from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, ServiceUnavailable, Unauthorized
from app.core.rate_limit import hit
from app.core.redis import get_redis
from app.core.security import hash_password, verify_password
from app.db.session import set_tenant
from app.models import Tenant, User
from app.models.enums import Role
from app.schemas.auth import (
    AuthorizeUrl,
    GithubCallbackIn,
    LoginIn,
    MeOut,
    RefreshIn,
    RegisterIn,
    SwitchTenantIn,
    TenantSummary,
    TokenPair,
    UserOut,
)
from app.services import tenants as tenant_service
from app.services.tokens import consume_refresh_token, issue_pair, revoke_family

router = APIRouter(prefix="/auth", tags=["auth"])

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"  # noqa: S105
GITHUB_API = "https://api.github.com"


async def _login_rate_limit(request: Request) -> None:
    ip = client_ip(request) or "unknown"
    await hit(f"login:{ip}", get_settings().login_rate_limit_per_minute)


@router.post("/register", response_model=TokenPair, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterIn, uow: UoW, _: Annotated[None, Depends(_login_rate_limit)]
) -> TokenPair:
    session = uow.session
    email = body.email.lower()
    if await session.scalar(select(User.id).where(User.email == email)):
        raise Conflict("An account with this e-mail already exists. Log in instead.")
    user = User(email=email, name=body.name, password_hash=hash_password(body.password))
    session.add(user)
    await session.flush()
    tenant = await tenant_service.create_tenant(session, body.company_name, user)
    return await issue_pair(session, user.id, tenant.id, Role.OWNER)


async def _password_login(uow: UoW, email: str, password: str, slug: str | None) -> TokenPair:
    session = uow.session
    # Per-account limit on top of the per-IP one, against password spraying from many IPs.
    await hit(f"login-account:{email.lower()[:100]}", get_settings().login_rate_limit_per_minute)
    user = await session.scalar(select(User).where(User.email == email.lower()))
    # verify_password always runs Argon2, so unknown e-mails take as long as wrong passwords.
    if not verify_password(password, user.password_hash if user else None) or user is None:
        raise Unauthorized("Incorrect e-mail or password")
    if not user.is_active:
        raise Unauthorized("Account disabled")
    return await _issue_for_tenant(uow, user, slug=slug)


async def _issue_for_tenant(
    uow: UoW, user: User, *, slug: str | None = None, tenant_id: uuid.UUID | None = None
) -> TokenPair:
    session = uow.session
    memberships = dict(await tenant_service.memberships_of(session, user.id))
    if not memberships:
        raise Forbidden("This account does not belong to any workspace")
    if slug is not None:
        tenant_id = await session.scalar(select(Tenant.id).where(Tenant.slug == slug))
    if tenant_id is None:
        tenant_id = next(iter(memberships))
    if tenant_id not in memberships:
        raise Forbidden("You are not a member of that workspace")
    await set_tenant(session, tenant_id)
    return await issue_pair(session, user.id, tenant_id, memberships[tenant_id])


@router.post("/login", response_model=TokenPair)
async def login(
    body: LoginIn, uow: UoW, _: Annotated[None, Depends(_login_rate_limit)]
) -> TokenPair:
    return await _password_login(uow, body.email, body.password, body.tenant_slug)


@router.post("/token", response_model=TokenPair, include_in_schema=True)
async def token(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    uow: UoW,
    _: Annotated[None, Depends(_login_rate_limit)],
) -> TokenPair:
    """OAuth2 password flow (used by the interactive docs' Authorize button)."""
    return await _password_login(uow, form.username, form.password, None)


@router.post("/refresh", response_model=TokenPair)
async def refresh(body: RefreshIn, uow: UoW) -> TokenPair:
    session = uow.session
    old = await consume_refresh_token(session, body.refresh_token)
    memberships = dict(await tenant_service.memberships_of(session, old.user_id))
    role = memberships.get(old.tenant_id)
    if role is None:
        raise Unauthorized("Membership no longer exists")
    await set_tenant(session, old.tenant_id)
    return await issue_pair(session, old.user_id, old.tenant_id, role, family_id=old.family_id)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshIn, uow: UoW) -> None:
    try:
        token = await consume_refresh_token(uow.session, body.refresh_token)
    except Unauthorized:
        return
    await revoke_family(uow.session, token.family_id)


@router.get("/me", response_model=MeOut)
async def me(principal: CurrentPrincipal, uow: UoW) -> MeOut:
    user_id = require_user(principal)
    session = uow.session
    user = await session.get(User, user_id)
    assert user is not None
    memberships = await tenant_service.memberships_of(session, user_id)
    tenants = (
        await session.scalars(select(Tenant).where(Tenant.id.in_([t for t, _ in memberships])))
    ).all()
    by_id = {t.id: t for t in tenants}
    summaries = [
        TenantSummary(id=t, name=by_id[t].name, slug=by_id[t].slug, plan=by_id[t].plan, role=r)
        for t, r in memberships
    ]
    current = next(s for s in summaries if s.id == principal.tenant_id)
    return MeOut(
        user=UserOut.model_validate(user),
        tenant=current,
        permissions=sorted(p.value for p in principal.permissions),
        tenants=summaries,
    )


@router.post("/switch-tenant", response_model=TokenPair)
async def switch_tenant(body: SwitchTenantIn, principal: CurrentPrincipal, uow: UoW) -> TokenPair:
    user = await uow.session.get(User, require_user(principal))
    assert user is not None
    return await _issue_for_tenant(uow, user, tenant_id=body.tenant_id)


# ---------- GitHub OAuth 2.0 (authorization code + PKCE) ----------


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


@router.get("/github/authorize", response_model=AuthorizeUrl)
async def github_authorize() -> AuthorizeUrl:
    settings = get_settings()
    if not settings.github_enabled:
        raise ServiceUnavailable("GitHub login is not configured")
    state = secrets.token_urlsafe(24)
    verifier, challenge = _pkce_pair()
    await get_redis().set(f"oauth:github:{state}", verifier, ex=600)
    query = urlencode(
        {
            "client_id": settings.github_client_id,
            "redirect_uri": f"{settings.frontend_url}/auth/github/callback",
            "scope": "read:user user:email",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return AuthorizeUrl(url=f"{GITHUB_AUTHORIZE_URL}?{query}")


async def _github_identity(code: str, verifier: str) -> tuple[int, str, str]:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=10) as client:
        token_res = await client.post(
            GITHUB_TOKEN_URL,
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.github_client_id,
                "client_secret": settings.github_client_secret.get_secret_value(),
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": f"{settings.frontend_url}/auth/github/callback",
            },
        )
        access = token_res.json().get("access_token")
        if not access:
            raise Unauthorized("GitHub rejected the authorization code")
        headers = {"Authorization": f"Bearer {access}", "Accept": "application/vnd.github+json"}
        profile = (await client.get(f"{GITHUB_API}/user", headers=headers)).json()
        emails = (await client.get(f"{GITHUB_API}/user/emails", headers=headers)).json()
    primary = next((e["email"] for e in emails if e.get("primary") and e.get("verified")), None)
    if primary is None:
        raise Unauthorized("Your GitHub account has no verified primary e-mail")
    return int(profile["id"]), primary.lower(), profile.get("name") or profile["login"]


@router.post("/github/callback", response_model=TokenPair)
async def github_callback(body: GithubCallbackIn, uow: UoW) -> TokenPair:
    verifier = await get_redis().getdel(f"oauth:github:{body.state}")
    if not isinstance(verifier, str):
        raise Unauthorized("Invalid or expired OAuth state")
    github_id, email, name = await _github_identity(body.code, verifier)
    session = uow.session
    user = await session.scalar(select(User).where(User.github_id == github_id))
    if user is None:
        # Link by verified e-mail, or create the account with a personal workspace.
        user = await session.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(email=email, name=name, github_id=github_id)
            session.add(user)
            await session.flush()
            await tenant_service.create_tenant(session, f"{name}'s workspace", user)
        else:
            user.github_id = github_id
    return await _issue_for_tenant(uow, user)
