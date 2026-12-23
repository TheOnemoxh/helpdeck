import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import and_, case, func, or_, select, text, update

from app.api.deps import (
    CurrentPrincipal,
    Principal,
    UoW,
    bearer_scheme,
    client_ip,
    require,
    require_user,
)
from app.core.config import get_settings
from app.core.errors import AppError, Conflict, Forbidden, NotFound, PlanLimitReached
from app.core.permissions import Permission, can_assign_role
from app.core.plans import PLAN_LIMITS
from app.core.security import (
    decode_access_token,
    hash_password,
    new_opaque_token,
    sha256,
    verify_password,
)
from app.db.session import set_tenant
from app.models import (
    ApiKey,
    AuditEvent,
    Invitation,
    Membership,
    SlaPolicy,
    Tenant,
    Ticket,
    User,
)
from app.models.enums import Role, TicketStatus
from app.schemas.auth import TokenPair
from app.schemas.common import Page
from app.schemas.team import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    AuditEventOut,
    InvitationAccept,
    InvitationCreate,
    InvitationOut,
    InvitationPreview,
    MemberOut,
    MemberUpdate,
    SlaPolicyIn,
    SlaPolicyOut,
    TenantDelete,
    TenantOut,
    TenantUpdate,
)
from app.services import audit, email, events, mail_channel
from app.services import tenants as tenant_service
from app.services.pagination import decode_cursor, encode_cursor
from app.services.tokens import issue_pair

router = APIRouter(tags=["workspace"])

Reader = Annotated[Principal, Depends(require(Permission.MEMBER_READ))]
Manager = Annotated[Principal, Depends(require(Permission.MEMBER_MANAGE))]
SettingsAdmin = Annotated[Principal, Depends(require(Permission.SETTINGS_MANAGE))]
KeyAdmin = Annotated[Principal, Depends(require(Permission.API_KEY_MANAGE))]
TenantOwner = Annotated[Principal, Depends(require(Permission.TENANT_DELETE))]
Auditor = Annotated[Principal, Depends(require(Permission.AUDIT_READ))]

INVITATION_TTL = timedelta(days=7)
# Addresses whose invitation link the public demo may show on screen (no real inbox behind).
DEMO_INVITE_DOMAINS = ("northwind-demo.com", "example.com", "example.org", "example.net")


# ---------------- Workspace ----------------


@router.get("/tenant", response_model=TenantOut)
async def get_current_tenant(uow: UoW, principal: Reader) -> TenantOut:
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id)
    out = TenantOut.model_validate(tenant)
    out.inbound_address = mail_channel.tenant_inbound_address(tenant.id)
    return out


@router.patch("/tenant", response_model=TenantOut)
async def update_tenant(
    body: TenantUpdate, uow: UoW, principal: SettingsAdmin, request: Request
) -> Tenant:
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id)
    old = tenant.name
    tenant.name = body.name
    audit.record(
        uow, principal, "tenant.renamed", data={"from": old, "to": body.name}, ip=client_ip(request)
    )
    return tenant


@router.delete("/tenant", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tenant(body: TenantDelete, uow: UoW, principal: TenantOwner) -> Response:
    """Deletes the workspace and everything in it (tickets, members, keys, webhooks)."""
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id, lock=True)
    if body.confirm_name != tenant.name:
        raise AppError("Type the workspace name exactly to confirm", code="confirmation_mismatch")
    if tenant.stripe_subscription_id and tenant.subscription_status in ("active", "trialing"):
        raise AppError(
            "Cancel the subscription in the billing portal before deleting the workspace",
            code="subscription_active",
        )
    await uow.session.delete(tenant)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tenant/sla-policies", response_model=list[SlaPolicyOut])
async def list_sla(uow: UoW, _: Reader) -> list[SlaPolicy]:
    rows = await uow.session.scalars(select(SlaPolicy).order_by(SlaPolicy.first_response_minutes))
    return list(rows.all())


@router.put("/tenant/sla-policies", response_model=list[SlaPolicyOut])
async def update_sla(
    body: list[SlaPolicyIn], uow: UoW, principal: SettingsAdmin, request: Request
) -> list[SlaPolicy]:
    if len({item.priority for item in body}) != len(body):
        raise AppError("Each priority can appear only once", code="duplicate_priority")
    policies = {p.priority: p for p in (await uow.session.scalars(select(SlaPolicy))).all()}
    for item in body:
        policy = policies.get(item.priority)
        if policy is None:
            policy = SlaPolicy(tenant_id=principal.tenant_id, priority=item.priority)
            uow.session.add(policy)
        policy.first_response_minutes = item.first_response_minutes
        # Open tickets still waiting for a first reply follow the new target. A deadline that
        # moved into the future clears the breach; one now in the past is left to the watchdog,
        # which also sends the notifications.
        due = Ticket.created_at + timedelta(minutes=item.first_response_minutes)
        await uow.session.execute(
            update(Ticket)
            .where(
                Ticket.priority == item.priority,
                Ticket.first_response_at.is_(None),
                Ticket.status.in_([TicketStatus.OPEN, TicketStatus.PENDING]),
            )
            .values(
                sla_due_at=due,
                sla_breached=case((due > func.now(), False), else_=Ticket.sla_breached),
            )
        )
    audit.record(
        uow,
        principal,
        "sla.updated",
        data={i.priority.value: i.first_response_minutes for i in body},
        ip=client_ip(request),
    )
    await uow.session.flush()
    return await list_sla(uow, principal)


# ---------------- Members ----------------


@router.get("/members", response_model=list[MemberOut])
async def list_members(uow: UoW, _: Reader) -> list[MemberOut]:
    rows = await uow.session.execute(
        select(Membership, User).join(User, User.id == Membership.user_id).order_by(User.name)
    )
    return [
        MemberOut(user_id=u.id, name=u.name, email=u.email, role=m.role, joined_at=m.created_at)
        for m, u in rows.all()
    ]


async def _membership(uow: UoW, user_id: uuid.UUID, tenant_id: uuid.UUID) -> Membership:
    # Lock the tenant first: every role change and removal in a workspace is serialised, so two
    # concurrent demotions cannot both see "two owners" and leave the workspace with none.
    await tenant_service.get_tenant(uow.session, tenant_id, lock=True)
    membership = await uow.session.scalar(
        select(Membership).where(Membership.user_id == user_id).with_for_update()
    )
    if membership is None:
        raise NotFound("Member not found")
    return membership


async def _ensure_not_last_owner(uow: UoW, membership: Membership) -> None:
    if membership.role is Role.OWNER:
        owners = await uow.session.scalar(
            select(func.count()).select_from(Membership).where(Membership.role == Role.OWNER)
        )
        if (owners or 0) <= 1:
            raise AppError("A workspace needs at least one owner", code="last_owner")


@router.patch("/members/{user_id}", response_model=MemberOut)
async def change_role(
    user_id: uuid.UUID, body: MemberUpdate, uow: UoW, principal: Manager, request: Request
) -> MemberOut:
    membership = await _membership(uow, user_id, principal.tenant_id)
    if not (
        can_assign_role(principal.role, membership.role)
        and can_assign_role(principal.role, body.role)
    ):
        raise Forbidden("You cannot change this member to or from that role")
    if body.role is not Role.OWNER:
        await _ensure_not_last_owner(uow, membership)
    old = membership.role
    membership.role = body.role
    audit.record(
        uow,
        principal,
        "member.role_changed",
        target_type="user",
        target_id=user_id,
        data={"from": old.value, "to": body.role.value},
        ip=client_ip(request),
    )
    user = await uow.session.get(User, user_id)
    if user is None:
        raise NotFound("Member not found")
    return MemberOut(
        user_id=user.id,
        name=user.name,
        email=user.email,
        role=membership.role,
        joined_at=membership.created_at,
    )


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    user_id: uuid.UUID, uow: UoW, principal: Manager, request: Request
) -> Response:
    membership = await _membership(uow, user_id, principal.tenant_id)
    if user_id != principal.user_id and not can_assign_role(principal.role, membership.role):
        raise Forbidden("You cannot remove a member with that role")
    await _remove(uow, membership)
    audit.record(
        uow,
        principal,
        "member.removed",
        target_type="user",
        target_id=user_id,
        ip=client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/members/me/leave", status_code=status.HTTP_204_NO_CONTENT)
async def leave_workspace(principal: CurrentPrincipal, uow: UoW, request: Request) -> Response:
    """Any member can leave a workspace on their own, as long as an owner remains."""
    user_id = require_user(principal)
    membership = await _membership(uow, user_id, principal.tenant_id)
    await _remove(uow, membership)
    audit.record(
        uow, principal, "member.left", target_type="user", target_id=user_id, ip=client_ip(request)
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _remove(uow: UoW, membership: Membership) -> None:
    await _ensure_not_last_owner(uow, membership)
    # A former member must not keep tickets, nor receive SLA alerts about them.
    await uow.session.execute(
        update(Ticket).where(Ticket.assignee_id == membership.user_id).values(assignee_id=None)
    )
    await uow.session.delete(membership)


# ---------------- Invitations ----------------


@router.get("/invitations", response_model=list[InvitationOut])
async def list_invitations(uow: UoW, _: Manager) -> list[Invitation]:
    rows = await uow.session.scalars(
        select(Invitation)
        .where(Invitation.accepted_at.is_(None))
        .order_by(Invitation.created_at.desc())
    )
    return list(rows.all())


@router.post("/invitations", response_model=InvitationOut, status_code=status.HTTP_201_CREATED)
async def invite(
    body: InvitationCreate, uow: UoW, principal: Manager, request: Request
) -> InvitationOut:
    if not can_assign_role(principal.role, body.role):
        raise Forbidden(f"You cannot invite someone as {body.role.value}")
    session = uow.session
    tenant = await tenant_service.get_tenant(session, principal.tenant_id, lock=True)
    email_addr = body.email.lower()
    already = await session.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(User.email == email_addr)
    )
    if already:
        raise Conflict("That person is already a member")
    pending = await session.scalar(
        select(func.count())
        .select_from(Invitation)
        .where(Invitation.accepted_at.is_(None), Invitation.expires_at > func.now())
    )
    await tenant_service.ensure_seat_available(session, tenant, pending=pending or 0)
    raw = new_opaque_token()
    invitation = Invitation(
        tenant_id=principal.tenant_id,
        email=email_addr,
        role=body.role,
        token_hash=sha256(raw),
        invited_by_id=principal.user_id,
        expires_at=datetime.now(UTC) + INVITATION_TTL,
    )
    session.add(invitation)
    await session.flush()
    await session.refresh(invitation)
    link = f"{get_settings().frontend_url}/invite?token={raw}"
    email.send_after_commit(
        uow,
        email_addr,
        f"You're invited to {tenant.name} on Helpdeck",
        f"You have been invited to join {tenant.name} as {body.role.value}.\n\n"
        f"Accept the invitation (valid for 7 days):\n{link}\n",
    )
    audit.record(
        uow,
        principal,
        "invitation.created",
        target_type="invitation",
        target_id=invitation.id,
        data={"email": email_addr, "role": body.role.value},
        ip=client_ip(request),
    )
    out = InvitationOut.model_validate(invitation)
    # The demo sends no real e-mail, so it shows the link instead, but only for addresses
    # nobody owns: otherwise the inviter could accept on behalf of a real person.
    if get_settings().demo_mode and email_addr.rsplit("@", 1)[-1] in DEMO_INVITE_DOMAINS:
        out.invite_url = link
    return out


@router.delete("/invitations/{invitation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invitation(
    invitation_id: uuid.UUID, uow: UoW, principal: Manager, request: Request
) -> Response:
    invitation = await uow.session.get(Invitation, invitation_id)
    if invitation is None or invitation.accepted_at is not None:
        raise NotFound("Invitation not found")
    await uow.session.delete(invitation)
    audit.record(
        uow,
        principal,
        "invitation.revoked",
        target_type="invitation",
        target_id=invitation_id,
        ip=client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _open_invitation(uow: UoW, token: str) -> tuple[Invitation, Tenant]:
    token_hash = sha256(token)
    tenant_id = await uow.session.scalar(text("SELECT invitation_tenant(:h)"), {"h": token_hash})
    if tenant_id is None:
        raise NotFound("This invitation is invalid or has expired")
    await set_tenant(uow.session, tenant_id)
    invitation = await uow.session.scalar(
        select(Invitation).where(Invitation.token_hash == token_hash).with_for_update()
    )
    if invitation is None:
        raise NotFound("This invitation is invalid or has expired")
    return invitation, await tenant_service.get_tenant(uow.session, tenant_id, lock=True)


@router.get("/invitations/preview", response_model=InvitationPreview)
async def preview_invitation(token: str, uow: UoW) -> InvitationPreview:
    invitation, tenant = await _open_invitation(uow, token)
    user = await uow.session.scalar(select(User).where(User.email == invitation.email))
    return InvitationPreview(
        tenant_name=tenant.name,
        email=invitation.email,
        role=invitation.role,
        account_exists=user is not None,
        account_has_password=user is not None and user.password_hash is not None,
    )


def _session_user_id(bearer: HTTPAuthorizationCredentials | None) -> uuid.UUID | None:
    if bearer is None:
        return None
    try:
        return decode_access_token(bearer.credentials).user_id
    except jwt.PyJWTError:
        return None


@router.post("/invitations/accept", response_model=TokenPair)
async def accept_invitation(
    body: InvitationAccept,
    uow: UoW,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> TokenPair:
    session = uow.session
    invitation, tenant = await _open_invitation(uow, body.token)
    await tenant_service.ensure_seat_available(session, tenant)
    user = await session.scalar(select(User).where(User.email == invitation.email))
    now = datetime.now(UTC)
    if user is None:
        if not body.name or not body.password:
            raise AppError("Name and password are required to create your account")
        user = User(
            email=invitation.email,
            name=body.name,
            password_hash=hash_password(body.password),
            email_verified_at=now,  # the link arrived in this mailbox
        )
        session.add(user)
        await session.flush()
    else:
        # An existing account proves it is theirs: with its password, or, for accounts that
        # only ever signed in with GitHub, by being signed in as that same account.
        if user.password_hash is not None:
            if not verify_password(body.password or "", user.password_hash):
                raise Forbidden("Incorrect password for the existing account")
        elif _session_user_id(bearer) != user.id:
            raise Forbidden(
                "Sign in with GitHub as this account, then open the invitation link again",
                code="sign_in_required",
            )
        if not user.is_active:
            raise Forbidden("This account is disabled")
        user.email_verified_at = user.email_verified_at or now
        if await session.scalar(select(Membership.id).where(Membership.user_id == user.id)):
            raise Conflict("You are already a member of this workspace")
    session.add(Membership(tenant_id=tenant.id, user_id=user.id, role=invitation.role))
    invitation.accepted_at = now
    await session.flush()
    actor = Principal(tenant_id=tenant.id, role=invitation.role, user_id=user.id)
    audit.record(uow, actor, "member.joined", target_type="user", target_id=user.id)
    await events.emit(
        uow,
        tenant.id,
        "member.joined",
        {"user_id": str(user.id), "email": user.email, "role": invitation.role.value},
    )
    return await issue_pair(session, user.id, tenant.id, invitation.role)


# ---------------- API keys ----------------


@router.get("/api-keys", response_model=list[ApiKeyOut])
async def list_api_keys(uow: UoW, _: KeyAdmin) -> list[ApiKey]:
    rows = await uow.session.scalars(select(ApiKey).order_by(ApiKey.created_at.desc()))
    return list(rows.all())


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    body: ApiKeyCreate, uow: UoW, principal: KeyAdmin, request: Request
) -> ApiKeyCreated:
    require_user(principal)
    if body.role is Role.OWNER or not can_assign_role(principal.role, body.role):
        raise Forbidden(f"API keys cannot have the {body.role.value} role")
    tenant = await tenant_service.get_tenant(uow.session, principal.tenant_id, lock=True)
    active = await uow.session.scalar(
        select(func.count()).select_from(ApiKey).where(ApiKey.revoked_at.is_(None))
    )
    if (active or 0) >= PLAN_LIMITS[tenant.plan].api_keys:
        raise PlanLimitReached("API key limit reached for your plan")
    prefix = f"hd_{new_opaque_token(6)[:8]}"
    raw = f"{prefix}_{new_opaque_token(32)}"
    key = ApiKey(
        tenant_id=principal.tenant_id,
        name=body.name,
        prefix=prefix,
        key_hash=sha256(raw),
        role=body.role,
        created_by_id=principal.user_id,
    )
    uow.session.add(key)
    await uow.session.flush()
    await uow.session.refresh(key)
    audit.record(
        uow,
        principal,
        "api_key.created",
        target_type="api_key",
        target_id=key.id,
        data={"name": body.name, "role": body.role.value},
        ip=client_ip(request),
    )
    return ApiKeyCreated(**ApiKeyOut.model_validate(key).model_dump(), key=raw)


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    key_id: uuid.UUID, uow: UoW, principal: KeyAdmin, request: Request
) -> Response:
    key = await uow.session.get(ApiKey, key_id)
    if key is None or key.revoked_at is not None:
        raise NotFound("API key not found")
    key.revoked_at = datetime.now(UTC)
    audit.record(
        uow,
        principal,
        "api_key.revoked",
        target_type="api_key",
        target_id=key_id,
        ip=client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Audit log ----------------


@router.get("/audit-events", response_model=Page[AuditEventOut])
async def list_audit_events(
    uow: UoW,
    _: Auditor,
    action: str | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> Page[AuditEventOut]:
    stmt = select(AuditEvent)
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    if cursor:
        created, row_id = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                AuditEvent.created_at < created,
                and_(AuditEvent.created_at == created, AuditEvent.id < row_id),
            )
        )
    rows = list(
        (
            await uow.session.scalars(
                stmt.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit + 1)
            )
        ).all()
    )
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor(rows[-1].created_at, rows[-1].id)
    return Page(items=[AuditEventOut.model_validate(r) for r in rows], next_cursor=next_cursor)
