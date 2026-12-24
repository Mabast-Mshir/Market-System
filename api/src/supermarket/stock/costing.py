"""Pure cost rules: unit costs and the weighted average cost of the stock on hand.

A unit cost is in micro-minor per base unit (piece or gram). None means unknown, never 0.
"""

from collections.abc import Iterable
from typing import NamedTuple

from supermarket.checkout.rules import divide_round

MICRO = 1_000_000
MAX_PACK_COST_MINOR = 10**12
MAX_PACK_SIZE = 1_000_000


def unit_cost_micro(pack_cost_minor: int, pack_size: int) -> int:
    """The cost of one base unit of a pack holding `pack_size` of them."""
    if not 0 <= pack_cost_minor <= MAX_PACK_COST_MINOR:
        raise ValueError("pack_cost_invalid")
    if not 1 <= pack_size <= MAX_PACK_SIZE:
        raise ValueError("pack_size_invalid")
    return divide_round(pack_cost_minor * MICRO, pack_size)


def average_after_receipt(
    balance: int, average: int | None, received: int, cost: int | None
) -> int | None:
    if cost is None:
        return average
    if balance <= 0 or average is None:
        return cost
    return divide_round(balance * average + received * cost, balance + received)


class Receipt(NamedTuple):
    """Goods received, and what happened between them and the next goods received: by how much all
    other movements changed the stock, and the first cost that a stock count found for a product
    that had none."""

    quantity: int  # 0: they never came
    cost: int | None
    moved_after: int
    found_after: int | None = None


class Replay(NamedTuple):
    before: list[tuple[int, int | None]]  # the balance and the average each receipt found
    balance: int
    average: int | None


def replay(balance: int, average: int | None, receipts: Iterable[Receipt]) -> Replay:
    """The history of a product's stock from a known point on. Only goods received change a
    known average, so what else moved between two receipts counts as one sum."""
    before = []
    for quantity, cost, moved_after, found_after in receipts:
        before.append((balance, average))
        if quantity:
            average = average_after_receipt(balance, average, quantity, cost)
        if average is None:
            average = found_after
        balance += quantity + moved_after
    return Replay(before, balance, average)


def value_minor(quantity: int, average: int | None) -> int | None:
    if quantity <= 0:
        return 0
    if average is None:
        return None
    return divide_round(quantity * average, MICRO)
