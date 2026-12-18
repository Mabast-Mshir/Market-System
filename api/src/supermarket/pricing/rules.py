from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from supermarket.core.money import InvalidAmount, parse_amount

MAX_RATE_BP = 10000


def parse_percent_bp(text: str) -> int:
    """Parse a percentage ("7.25") into basis points (725): 0-100, at most 2 decimals."""
    bp = parse_amount(text, 2)  # same strictness as money; hundredths of a percent are bp
    if bp > MAX_RATE_BP:
        raise InvalidAmount(f"percentage out of range: {text[:40]!r}")
    return bp


@dataclass(frozen=True)
class RateRow:
    id: UUID
    rate_bp: int
    effective_from: datetime
    created_at: datetime


def rate_at(rows: Sequence[RateRow], at: datetime) -> int | None:
    """The rate in force at `at`: latest effective_from <= at; ties go to the latest
    created_at, then the greatest id (UUIDv7, so time-ordered)."""
    due = [r for r in rows if r.effective_from <= at]
    if not due:
        return None
    return max(due, key=lambda r: (r.effective_from, r.created_at, r.id)).rate_bp


@dataclass(frozen=True)
class PriceRow:
    id: UUID
    amount_minor: int
    effective_from: datetime
    effective_to: datetime | None
    created_at: datetime
    cancelled_at: datetime | None


def effective_price(rows: Sequence[PriceRow], at: datetime) -> PriceRow | None:
    """The price in force at `at`: not cancelled, started, not ended; the greatest
    (effective_from, created_at, id) wins (id is UUIDv7, so time-ordered)."""
    live = [
        r
        for r in rows
        if r.cancelled_at is None
        and r.effective_from <= at
        and (r.effective_to is None or at < r.effective_to)
    ]
    if not live:
        return None
    return max(live, key=lambda r: (r.effective_from, r.created_at, r.id))
