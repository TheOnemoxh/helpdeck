import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

import httpx
import structlog
from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, func, select

from app.api.deps import CurrentPrincipal, UoW, client_ip, require_user
from app.core.config import get_settings
from app.core.errors import (
    AppError,
    Conflict,
    Forbidden,
    ServiceUnavailable,
    Unauthorized,
    UpstreamError,
)
from app.core.metrics import LOGIN_FAILURES
from app.core.rate_limit import ensure_below, hit, record
from app.core.security import hash_password, sha256, verify_password
from app.db.session import set_tenant
from app.models import Membership, OAuthState, Tenant, User
from app.models.enums import Role
from app.schemas.auth import (
    AuthorizeUrl,
    DeleteAccountIn,
    ForgotPasswordIn,
    GithubCallbackIn,
    LoginIn,
    MeOut,
    ProfileUpdate,
    RefreshIn,
    RegisterIn,
    ResetPasswordIn,
    SwitchTenantIn,
    TenantSummary,
    TokenIn,
    TokenPair,
    UserOut,
)
from app.services import accounts
from app.services import tenants as tenant_service
from app.services.tokens import consume_refresh_token, issue_pair, revoke_family

router = APIRouter(prefix="/auth", tags=["auth"])
log = structlog.get_logger("auth")

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"  # noqa: S105
GITHUB_API = "https://api.github.com"
OAUTH_STATE_TTL = timedelta(minutes=10)


async def _login_rate_limit(request: Request) -> None:
    ip = client_ip(request) or "unknown"
    await hit(f"login:{ip}", get_settings().login_rate_limit_per_minute)


async def _user(uow: UoW, user_id: uuid.UUID) -> User:
    user = await uow.session.get(User, user_id)
    if user is None or not user.is_active:
        raise Unauthorized("Account disabled")
    return user


@router.post("/register", response_model=TokenPair, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterIn, uow: UoW, _: Annotated[None, Depends(_login_rate_limit)]
) -> TokenPair:
    session = uow.session
    email = body.email.lower()
    # Known trade-off (SECURITY.md): this reveals that an address has an account. It is
    # rate-limited per IP, and the alternative (silent sign-up by e-mail only) hurts usability.
    if await session.scalar(select(User.id).where(User.email == email)):
        raise Conflict("An account with this e-mail already exists. Log in instead.")
    user = User(email=email, name=body.name, password_hash=hash_password(body.password))
    session.add(user)
    await session.flush()
    tenant = await tenant_service.create_tenant(session, body.company_name, user)
    await accounts.send_verification(uow, user)
    return await issue_pair(session, user.id, tenant.id, Role.OWNER)


async def _password_login(
    uow: UoW, request: Request, email: str, password: str, slug: str | None
) -> TokenPair:
    session = uow.session
    settings = get_settings()
    email = email.lower()[:254]
    ip = client_ip(request) or "unknown"
    # Only failures count, so nobody can lock a person out by sending their e-mail a few
    # times. Per (account, IP) at the normal limit; per account across all IPs, a higher one
    # still stops password spraying from many addresses.
    keys = (
        (f"login-fail:{email}:{ip}", settings.login_rate_limit_per_minute),
        (f"login-fail:{email}", settings.login_rate_limit_per_minute * 5),
    )
    for key, limit in keys:
        await ensure_below(key, limit)
    user = await session.scalar(select(User).where(User.email == email))
    # verify_password always runs Argon2, so unknown e-mails take as long as wrong passwords.
    if not verify_password(password, user.password_hash if user else None) or user is None:
        LOGIN_FAILURES.inc()
        for key, _ in keys:
            await record(key)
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
    body: LoginIn, uow: UoW, request: Request, _: Annotated[None, Depends(_login_rate_limit)]
) -> TokenPair:
    return await _password_login(uow, request, body.email, body.password, body.tenant_slug)


@router.post("/token", response_model=TokenPair, include_in_schema=True)
async def token(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    uow: UoW,
    request: Request,
    _: Annotated[None, Depends(_login_rate_limit)],
) -> TokenPair:
    """OAuth2 password flow (used by the interactive docs' Authorize button)."""
    return await _password_login(uow, request, form.username, form.password, None)


@router.post("/refresh", response_model=TokenPair)
async def refresh(body: RefreshIn, uow: UoW) -> TokenPair:
    session = uow.session
    old = await consume_refresh_token(session, body.refresh_token)
    user = await session.get(User, old.user_id)
    if user is None or not user.is_active:
        await revoke_family(session, old.family_id)
        raise Unauthorized("Account disabled")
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
    user = await _user(uow, user_id)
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
        user=UserOut.of(user),
        tenant=current,
        permissions=sorted(p.value for p in principal.permissions),
        tenants=summaries,
    )


@router.patch("/me", response_model=UserOut)
async def update_profile(body: ProfileUpdate, principal: CurrentPrincipal, uow: UoW) -> UserOut:
    user = await _user(uow, require_user(principal))
    if body.name is not None:
        user.name = body.name
    if body.new_password is not None:
        # Changing a password needs the current one, so a stolen session cannot take over.
        if user.password_hash is not None and not verify_password(
            body.current_password or "", user.password_hash
        ):
            raise Forbidden("Your current password is not correct")
        user.password_hash = hash_password(body.new_password)
        await accounts.revoke_all_sessions(uow.session, user.id)
    return UserOut.of(user)


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(body: DeleteAccountIn, principal: CurrentPrincipal, uow: UoW) -> Response:
    """Deletes the person and every workspace where they are the only member (habeas data)."""
    session = uow.session
    user = await _user(uow, require_user(principal))
    if user.password_hash is not None and not verify_password(
        body.password or "", user.password_hash
    ):
        raise Forbidden("Your password is not correct")
    sole_workspaces = []
    for tenant_id, role in await tenant_service.memberships_of(session, user.id):
        await set_tenant(session, tenant_id)
        members = await session.scalar(select(func.count()).select_from(Membership)) or 0
        if members <= 1:
            sole_workspaces.append(tenant_id)
            continue
        if role is Role.OWNER:
            owners = await session.scalar(
                select(func.count()).select_from(Membership).where(Membership.role == Role.OWNER)
            )
            if (owners or 0) <= 1:
                name = (await tenant_service.get_tenant(session, tenant_id)).name
                raise AppError(
                    f"Make someone else an owner of {name} before deleting your account",
                    code="last_owner",
                )
    if sole_workspaces:
        await session.execute(delete(Tenant).where(Tenant.id.in_(sole_workspaces)))
    await session.delete(user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/switch-tenant", response_model=TokenPair)
async def switch_tenant(body: SwitchTenantIn, principal: CurrentPrincipal, uow: UoW) -> TokenPair:
    user = await _user(uow, require_user(principal))
    return await _issue_for_tenant(uow, user, tenant_id=body.tenant_id)


# ---------- E-mail verification and password reset ----------


@router.post("/verify-email", response_model=UserOut)
async def verify_email(body: TokenIn, uow: UoW) -> UserOut:
    user = await accounts.consume(uow.session, body.token, accounts.VERIFY_EMAIL)
    user.email_verified_at = user.email_verified_at or datetime.now(UTC)
    return UserOut.of(user)


@router.post("/verify-email/resend", status_code=status.HTTP_202_ACCEPTED)
async def resend_verification(principal: CurrentPrincipal, uow: UoW) -> None:
    user = await _user(uow, require_user(principal))
    await hit(f"verify-resend:{user.id}", 3, window_seconds=3600)
    if user.email_verified_at is None:
        await accounts.send_verification(uow, user)


@router.post("/password/forgot", status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(
    body: ForgotPasswordIn, uow: UoW, _: Annotated[None, Depends(_login_rate_limit)]
) -> dict[str, str]:
    # Same answer whether or not the account exists, so this cannot be used to find accounts.
    await hit(f"forgot:{body.email.lower()[:254]}", 3, window_seconds=3600)
    user = await accounts.user_by_email(uow.session, body.email)
    if user is not None and user.is_active and user.demo_expires_at is None:
        await accounts.send_password_reset(uow, user)
    return {"detail": "If that address has an account, a reset link is on its way."}


@router.post("/password/reset", response_model=TokenPair)
async def reset_password(
    body: ResetPasswordIn, uow: UoW, _: Annotated[None, Depends(_login_rate_limit)]
) -> TokenPair:
    user = await accounts.consume(uow.session, body.token, accounts.RESET_PASSWORD)
    user.password_hash = hash_password(body.password)
    # Reading the link proves the mailbox; every other session is signed out.
    user.email_verified_at = user.email_verified_at or datetime.now(UTC)
    await accounts.revoke_all_sessions(uow.session, user.id)
    return await _issue_for_tenant(uow, user)


# ---------- GitHub OAuth 2.0 (authorization code + PKCE) ----------


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


@router.get("/github/authorize", response_model=AuthorizeUrl)
async def github_authorize(uow: UoW, request: Request) -> AuthorizeUrl:
    settings = get_settings()
    if not settings.github_enabled:
        raise ServiceUnavailable("GitHub login is not configured")
    await hit(f"oauth-start:{client_ip(request) or 'unknown'}", 20)
    state = secrets.token_urlsafe(24)
    browser_key = secrets.token_urlsafe(24)
    verifier, challenge = _pkce_pair()
    now = datetime.now(UTC)
    await uow.session.execute(delete(OAuthState).where(OAuthState.expires_at < now))
    uow.session.add(
        OAuthState(
            state_hash=sha256(state),
            verifier=verifier,
            browser_key_hash=sha256(browser_key),
            expires_at=now + OAUTH_STATE_TTL,
        )
    )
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
    return AuthorizeUrl(url=f"{GITHUB_AUTHORIZE_URL}?{query}", browser_key=browser_key)


class _GithubUser(BaseModel):
    id: int
    login: str
    name: str | None = None


class _GithubEmail(BaseModel):
    email: str
    primary: bool = False
    verified: bool = False


async def _github_json(response: httpx.Response) -> Any:
    if response.status_code != 200:
        log.warning("github.bad_status", url=str(response.request.url), status=response.status_code)
        raise UpstreamError("GitHub did not answer as expected. Try again in a minute.")
    return response.json()


async def _github_identity(code: str, verifier: str) -> tuple[int, str, str]:
    settings = get_settings()
    try:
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
            token_body = await _github_json(token_res)
            access = token_body.get("access_token") if isinstance(token_body, dict) else None
            if not isinstance(access, str) or not access:
                raise Unauthorized("GitHub rejected the authorization code")
            headers = {"Authorization": f"Bearer {access}", "Accept": "application/vnd.github+json"}
            profile = _GithubUser.model_validate(
                await _github_json(await client.get(f"{GITHUB_API}/user", headers=headers))
            )
            raw_emails = await _github_json(
                await client.get(f"{GITHUB_API}/user/emails", headers=headers)
            )
            emails = [_GithubEmail.model_validate(e) for e in raw_emails]
    except httpx.HTTPError as exc:
        raise UpstreamError("Could not reach GitHub. Try again in a minute.") from exc
    except (ValidationError, TypeError) as exc:
        raise UpstreamError("GitHub sent an unexpected answer.") from exc
    primary = next((e.email for e in emails if e.primary and e.verified), None)
    if primary is None:
        raise Unauthorized("Your GitHub account has no verified primary e-mail")
    return profile.id, primary.lower(), profile.name or profile.login


@router.post("/github/callback", response_model=TokenPair)
async def github_callback(body: GithubCallbackIn, uow: UoW) -> TokenPair:
    session = uow.session
    pending = await session.scalar(
        delete(OAuthState).where(OAuthState.state_hash == sha256(body.state)).returning(OAuthState)
    )
    if pending is None or pending.expires_at <= datetime.now(UTC):
        raise Unauthorized("Invalid or expired OAuth state")
    # The state must come back to the browser that asked for it: a callback link crafted from
    # someone else's login (login CSRF) does not carry that browser's key.
    if not hmac.compare_digest(pending.browser_key_hash, sha256(body.browser_key)):
        raise Unauthorized("This sign-in was started in another browser")
    github_id, email, name = await _github_identity(body.code, pending.verifier)
    user = await session.scalar(select(User).where(User.github_id == github_id))
    if user is None:
        user = await session.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(
                email=email, name=name, github_id=github_id, email_verified_at=datetime.now(UTC)
            )
            session.add(user)
            await session.flush()
            await tenant_service.create_tenant(session, f"{name}'s workspace", user)
        elif user.email_verified_at is None:
            # Linking to an unconfirmed address would let whoever registered it first (with a
            # password they know) receive the real owner's GitHub sign-in: pre-hijacking.
            raise Conflict(
                "An account with this e-mail exists but its address is not confirmed. "
                "Sign in with your password and confirm your e-mail first.",
                code="email_not_verified",
            )
        else:
            user.github_id = github_id
    if not user.is_active:
        raise Unauthorized("Account disabled")
    return await _issue_for_tenant(uow, user)
