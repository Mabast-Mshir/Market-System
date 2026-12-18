from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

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
    rate_bp: int
    effective_from: datetime
    created_at: datetime


def rate_at(rows: Sequence[RateRow], at: datetime) -> int | None:
    """The rate in force at `at`: latest effective_from <= at, ties to the latest created_at."""
    due = [r for r in rows if r.effective_from <= at]
    if not due:
        return None
    return max(due, key=lambda r: (r.effective_from, r.created_at)).rate_bp
