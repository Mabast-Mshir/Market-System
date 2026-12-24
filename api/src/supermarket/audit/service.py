from datetime import date, datetime, time
from typing import Any
from uuid import UUID

from sqlalchemy import insert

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


def entry_values(
    ctx: Ctx,
    *,
    action: str,
    entity_type: str,
    entity_id: UUID | str,
    before: dict | None = None,
    after: dict | None = None,
    reason: str | None = None,
    approved_by: UUID | None = None,
) -> dict[str, Any]:
    """The column values of one audit row; shared by `record` and the bulk path."""
    return {
        "id": uuid7(),
        "occurred_at": ctx.clock.now(),
        "store_id": ctx.store_id,
        "actor_user_id": ctx.actor.user_id,
        "actor_label": ctx.actor.label,
        "source": ctx.actor.source,
        "action": action,
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "before": _jsonable(before),
        "after": _jsonable(after),
        "reason": reason,
        "till_id": ctx.till_id,
        "approved_by": approved_by,
    }


def record(
    ctx: Ctx,
    *,
    action: str,
    entity_type: str,
    entity_id: UUID | str,
    before: dict | None = None,
    after: dict | None = None,
    reason: str | None = None,
    approved_by: UUID | None = None,
) -> UUID:
    values = entry_values(
        ctx,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        before=before,
        after=after,
        reason=reason,
        approved_by=approved_by,
    )
    ctx.session.add(AuditLog(**values))
    ctx.session.flush()
    return values["id"]


def record_many(ctx: Ctx, entries: list[dict[str, Any]]) -> None:
    """Insert rows built with `entry_values` in a few batched statements.

    The ORM leaves None values out and starts a new statement whenever the columns differ from
    the row before, so rows with the same columns are put together. Their ids keep the order in
    which they were built."""
    if entries:
        rows = sorted(entries, key=lambda entry: [value is None for value in entry.values()])
        ctx.session.execute(insert(AuditLog), rows)
