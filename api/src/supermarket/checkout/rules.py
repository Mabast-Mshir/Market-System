"""Pure checkout rules: exact integer money arithmetic, tax, tenders, refunds, business day.

Standard library only. No floats anywhere in money maths.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo


class Rounding(StrEnum):
    HALF_UP = "half_up"
    HALF_EVEN = "half_even"


def divide_round(numerator: int, denominator: int, mode: Rounding = Rounding.HALF_UP) -> int:
    """Integer division rounded to nearest; halves go away from zero (HALF_UP) or to even."""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    negative = numerator < 0
    quotient, remainder = divmod(abs(numerator), denominator)
    twice = 2 * remainder
    if twice > denominator or (
        twice == denominator and (mode == Rounding.HALF_UP or quotient % 2 == 1)
    ):
        quotient += 1
    return -quotient if negative else quotient


def line_amount(
    *, unit_type: Literal["each", "weight"], quantity: int, unit_price_minor: int, mode: Rounding
) -> int:
    """Weight quantities are in thousandths of the unit; the amount is rounded once."""
    if unit_type == "weight":
        return divide_round(quantity * unit_price_minor, 1000, mode)
    return quantity * unit_price_minor


def line_tax(*, amount_minor: int, rate_bp: int, prices_include_tax: bool, mode: Rounding) -> int:
    if prices_include_tax:
        return divide_round(amount_minor * rate_bp, 10_000 + rate_bp, mode)
    return divide_round(amount_minor * rate_bp, 10_000, mode)


@dataclass(frozen=True)
class TaxedLine:
    amount_minor: int
    rate_bp: int


@dataclass(frozen=True)
class TaxBand:
    rate_bp: int
    amount_minor: int
    tax_minor: int


@dataclass(frozen=True)
class Totals:
    amount_minor: int
    tax_minor: int
    total_minor: int
    bands: tuple[TaxBand, ...]


def basket_totals(
    lines: Sequence[TaxedLine], *, prices_include_tax: bool, mode: Rounding
) -> Totals:
    """Tax is computed per line, then summed; bands are sorted by rate."""
    bands: dict[int, list[int]] = {}
    for line in lines:
        tax = line_tax(
            amount_minor=line.amount_minor,
            rate_bp=line.rate_bp,
            prices_include_tax=prices_include_tax,
            mode=mode,
        )
        band = bands.setdefault(line.rate_bp, [0, 0])
        band[0] += line.amount_minor
        band[1] += tax
    amount = sum(b[0] for b in bands.values())
    tax_total = sum(b[1] for b in bands.values())
    return Totals(
        amount_minor=amount,
        tax_minor=tax_total,
        total_minor=amount if prices_include_tax else amount + tax_total,
        bands=tuple(TaxBand(rate, b[0], b[1]) for rate, b in sorted(bands.items())),
    )


def cash_due(amount_minor: int, increment_minor: int) -> int:
    """Round half-up to the nearest multiple of the cash increment."""
    return divide_round(amount_minor, increment_minor) * increment_minor


@dataclass(frozen=True)
class TenderIn:
    method: str
    is_cash: bool
    amount_minor: int


@dataclass(frozen=True)
class Settlement:
    non_cash_minor: int
    cash_applied_minor: int
    cash_tendered_minor: int
    change_minor: int
    rounding_minor: int


class TenderError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def settle(total_minor: int, tenders: Sequence[TenderIn], cash_increment_minor: int) -> Settlement:
    if not tenders:
        if total_minor == 0:  # everything was free: there is nothing to pay
            return Settlement(0, 0, 0, 0, 0)
        raise TenderError("no_tenders")
    if any(t.amount_minor <= 0 for t in tenders):
        raise TenderError("non_positive")
    non_cash = sum(t.amount_minor for t in tenders if not t.is_cash)
    cash_tendered = sum(t.amount_minor for t in tenders if t.is_cash)
    if non_cash > total_minor:
        raise TenderError("non_cash_over_total")
    remainder = total_minor - non_cash
    if not any(t.is_cash for t in tenders):
        if remainder > 0:
            raise TenderError("underpaid")
        return Settlement(non_cash, 0, 0, 0, 0)
    cash_applied = cash_due(remainder, cash_increment_minor)
    if cash_tendered < cash_applied:
        raise TenderError("underpaid")
    if cash_applied == 0 and cash_tendered > 0:
        raise TenderError("overpaid")
    return Settlement(
        non_cash_minor=non_cash,
        cash_applied_minor=cash_applied,
        cash_tendered_minor=cash_tendered,
        change_minor=cash_tendered - cash_applied,
        rounding_minor=cash_applied - remainder,
    )


def refund_share(
    *,
    line_amount_minor: int,
    line_quantity: int,
    returned_before: int,
    refunded_before_minor: int,
    returning: int,
    mode: Rounding = Rounding.HALF_UP,
) -> int:
    """Cumulative share so any sequence of partial returns sums exactly to the line amount.
    Rounded with the store's tax rounding mode, like every other money split in checkout."""
    if returned_before + returning > line_quantity:
        raise ValueError("over_return")
    cumulative = divide_round(
        line_amount_minor * (returned_before + returning), line_quantity, mode
    )
    return cumulative - refunded_before_minor


def business_day(at: datetime, timezone: str, cutoff: time) -> date:
    local = at.astimezone(ZoneInfo(timezone))
    return local.date() if local.time() >= cutoff else local.date() - timedelta(days=1)


def business_day_end(day: date, timezone: str, cutoff: time) -> datetime:
    """The UTC instant the business day ends: the next day at the cut-off in the store's zone."""
    local = datetime.combine(day + timedelta(days=1), cutoff, tzinfo=ZoneInfo(timezone))
    return local.astimezone(UTC)


def is_card_number(text: str) -> bool:
    digits = text.replace(" ", "").replace("-", "")
    if not (digits.isascii() and digits.isdigit() and 13 <= len(digits) <= 19):
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_DIGIT_RUN = re.compile(r"[0-9](?:[\s./-]*[0-9])*")


def contains_card_number(text: str) -> bool:
    """True if free text holds a card-number-like digit run (whitespace, dots, slashes and
    dashes allowed between digits): any 13 to 19 digit stretch of it that passes Luhn."""
    for match in _DIGIT_RUN.finditer(text):
        digits = re.sub(r"[^0-9]", "", match.group())
        for size in range(13, 20):
            for start in range(len(digits) - size + 1):
                if is_card_number(digits[start : start + size]):
                    return True
    return False


def clean_reference(text: str) -> str:
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 40 or not cleaned.isprintable():
        raise ValueError("reference_invalid")
    if contains_card_number(cleaned):
        raise ValueError("card_number")
    return cleaned


def count_total(counts: Mapping[int, int], denominations: Sequence[int]) -> int:
    total = 0
    for denomination, count in counts.items():
        if denomination not in denominations:
            raise ValueError("unknown_denomination")
        if count < 0:
            raise ValueError("negative_count")
        total += denomination * count
    return total
