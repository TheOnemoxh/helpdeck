from typing import TYPE_CHECKING, Any

from app.db.session import UnitOfWork
from app.models import AuditEvent

if TYPE_CHECKING:
    from app.api.deps import Principal


def record(
    uow: UnitOfWork,
    principal: "Principal",
    action: str,
    *,
    target_type: str | None = None,
    target_id: object | None = None,
    data: dict[str, Any] | None = None,
    ip: str | None = None,
) -> None:
    """Audit rows are written in the same transaction as the change they describe."""
    uow.session.add(
        AuditEvent(
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            actor_api_key_id=principal.api_key_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            data=data or {},
            ip=ip,
        )
    )
