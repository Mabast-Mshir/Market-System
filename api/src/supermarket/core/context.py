from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.orm import Session

from supermarket.core.clock import Clock
from supermarket.core.settings import Settings


@dataclass(frozen=True)
class Actor:
    user_id: UUID | None
    label: str
    source: str  # "backoffice", "till", "cli" or "worker"


@dataclass(frozen=True)
class Ctx:
    session: Session
    clock: Clock
    actor: Actor
    store_id: UUID | None
    permissions: frozenset[str] = field(default_factory=frozenset)
    till_id: UUID | None = None
    settings: Settings | None = None  # set for request contexts; lockout policy for approvals
