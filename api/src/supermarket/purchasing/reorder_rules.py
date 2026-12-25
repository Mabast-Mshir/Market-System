"""Pure reorder rule: how many packs to suggest. Whole numbers only, so nothing is lost to
rounding. The shop runs the SQL in suggestions.py, which says the same for all products at once.
These functions are there to check it: a test holds the two together. Change both."""


def _ceil_div(a: int, b: int) -> int:
    return -(-a // b)


PACKS_MAX = 100_000  # what one order line holds


def packs_needed(
    available: int,
    min_level: int,
    reorder_level: int,
    sold: int,
    sales_days: int,
    lead_time_days: int,
    cover_days: int,
    pack_size: int,
) -> int:
    """Packs to order, 0 for none. `available` is the balance plus what is on order. `sold` (net
    of returns) in `sales_days` days gives the rate: enough is ordered to still hold the minimum
    once the goods have come and the days to cover have passed, and at least so much that stock
    and order are above the reorder level: otherwise the product would be suggested again the next
    day. All quantities in base units."""
    if available > reorder_level:
        return 0
    expected = _ceil_div(max(sold, 0) * (lead_time_days + cover_days), max(sales_days, 1))
    target = max(min_level + expected, reorder_level + 1)
    return _ceil_div(target - available, pack_size)


def suggest(
    available: int,
    min_level: int,
    reorder_level: int,
    sold: int,
    sales_days: int,
    lead_time_days: int,
    cover_days: int,
    pack_size: int,
) -> int:
    """`packs_needed`, but no more than an order line holds: a suggestion that needs more is
    capped, and says so."""
    needed = packs_needed(
        available,
        min_level,
        reorder_level,
        sold,
        sales_days,
        lead_time_days,
        cover_days,
        pack_size,
    )
    return min(needed, PACKS_MAX)
