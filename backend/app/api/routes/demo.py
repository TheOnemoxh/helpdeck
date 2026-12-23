"""Public demo: one private, short-lived sandbox workspace per visitor.

Sharing one demo login meant any visitor was the owner of the same workspace and could lock
others out or leave offensive content behind. Each visitor now gets a copy of the demo data
that nobody else can see, deleted after ``HELPDECK_DEMO_SANDBOX_HOURS``.
"""

from fastapi import APIRouter, Request, status

from app.api.deps import UoW, client_ip
from app.core.config import get_settings
from app.core.errors import NotFound
from app.core.metrics import DEMO_SANDBOXES
from app.core.rate_limit import hit
from app.db.session import set_tenant
from app.models.enums import Role
from app.schemas.auth import TokenPair
from app.scripts.seed import create_sandbox, purge_expired_sandboxes
from app.services.tokens import issue_pair

router = APIRouter(prefix="/demo", tags=["demo"])


@router.post("/session", response_model=TokenPair, status_code=status.HTTP_201_CREATED)
async def start_demo(uow: UoW, request: Request) -> TokenPair:
    if not get_settings().demo_mode:
        raise NotFound("Not found")
    await hit(f"demo:{client_ip(request) or 'unknown'}", 10, window_seconds=3600)
    await hit("demo:all", 300, window_seconds=3600)
    # Housekeeping rides along with new sessions, so expired sandboxes go away even between
    # the scheduled runs.
    await purge_expired_sandboxes(uow.session, limit=20)
    owner, tenant = await create_sandbox(uow)
    await set_tenant(uow.session, tenant.id)
    DEMO_SANDBOXES.inc()
    return await issue_pair(uow.session, owner.id, tenant.id, Role.OWNER)
