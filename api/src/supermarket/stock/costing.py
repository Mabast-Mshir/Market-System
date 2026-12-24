"""Pure cost rules: unit costs and the weighted average cost of the stock on hand.

A unit cost is in micro-minor per base unit (piece or gram). None means unknown, never 0.
"""

from supermarket.checkout.rules import divide_round

MICRO = 1_000_000
MAX_PACK_COST_MINOR = 10**12
MAX_PACK_SIZE = 1_000_000
MAX_UNIT_COST_MICRO = MAX_PACK_COST_MINOR * MICRO  # the dearest pack, holding one unit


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


def average_after_removal(
    balance: int, average: int | None, removed: int, cost: int | None
) -> int | None:
    """Take `removed` units back out at the `cost` they came in at. The average is kept when
    that cannot be worked out: nothing would be left, a cost is unknown, or the rest would
    have a negative value or cost more a unit than anything can."""
    left = balance - removed
    if average is None or cost is None or left <= 0:
        return average
    value = balance * average - removed * cost
    return divide_round(value, left) if 0 <= value <= left * MAX_UNIT_COST_MICRO else average


def average_after_correction(
    balance: int,
    average: int | None,
    old_quantity: int,
    old_cost: int | None,
    quantity: int,
    cost: int | None,
) -> int | None:
    """A delivery is taken back out as it was recorded, then received as it really was."""
    average = average_after_removal(balance, average, old_quantity, old_cost)
    if quantity == 0:
        return average
    return average_after_receipt(balance - old_quantity, average, quantity, cost)


def value_minor(quantity: int, average: int | None) -> int | None:
    if quantity <= 0:
        return 0
    if average is None:
        return None
    return divide_round(quantity * average, MICRO)
