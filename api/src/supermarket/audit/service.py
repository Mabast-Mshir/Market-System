from datetime import date, datetime, time
from typing import Any
from uuid import UUID

from supermarket.audit.models import AuditLog
from supermarket.core.context import Ctx
from supermarket.core.ids import uuid7


def _jsonable(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return value


def record(
    ctx: Ctx,
    *,
    action: str,
    entity_type: str,
    entity_id: UUID | str,
    before: dict | None = None,
    after: dict | None = None,
    reason: str | None = None,
) -> UUID:
    entry = AuditLog(
        id=uuid7(),
        occurred_at=ctx.clock.now(),
        store_id=ctx.store_id,
        actor_user_id=ctx.actor.user_id,
        actor_label=ctx.actor.label,
        source=ctx.actor.source,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        before=_jsonable(before),
        after=_jsonable(after),
        reason=reason,
    )
    ctx.session.add(entry)
    ctx.session.flush()
    return entry.id
