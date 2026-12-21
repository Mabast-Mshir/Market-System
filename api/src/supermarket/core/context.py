from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.orm import Session

from supermarket.core.clock import Clock


@dataclass(frozen=True)
class Actor:
    user_id: UUID | None
    label: str
    source: str  # "backoffice", "cli" or "worker"


@dataclass(frozen=True)
class Ctx:
    session: Session
    clock: Clock
    actor: Actor
    store_id: UUID | None
    permissions: frozenset[str] = field(default_factory=frozenset)
    till_id: UUID | None = None
