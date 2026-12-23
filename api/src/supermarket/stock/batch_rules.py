"""Pure batch rules: which batches stock going out is drawn from."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID


@dataclass(frozen=True)
class OpenBatch:
    id: UUID
    expiry_date: date
    received_at: datetime
    remaining: int


def draw(
    batches: Sequence[OpenBatch], quantity: int, *, first: UUID | None
) -> list[tuple[UUID, int]]:
    """(batch id, quantity) pairs: from the batch `first` names, then by earliest expiry, then
    oldest receipt, then id. The batches may cover less than `quantity`: the rest is stock with
    no known batch. A named batch that is empty or not among `batches` is skipped."""
    if quantity < 0:
        raise ValueError("quantity cannot be negative")
    drawn: list[tuple[UUID, int]] = []
    for b in sorted(batches, key=lambda b: (b.id != first, b.expiry_date, b.received_at, b.id)):
        if quantity == 0:
            break
        taken = min(quantity, b.remaining)
        if taken > 0:
            drawn.append((b.id, taken))
            quantity -= taken
    return drawn
