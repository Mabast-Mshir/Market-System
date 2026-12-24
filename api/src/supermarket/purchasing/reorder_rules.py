"""Pure reorder rule: how many packs to suggest. Whole numbers only, so nothing is lost to
rounding. suggestions.py says the same in SQL; a test holds the two together."""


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
    once the goods have come and the days to cover have passed. All quantities in base units."""
    if available > reorder_level:
        return 0
    expected = _ceil_div(max(sold, 0) * (lead_time_days + cover_days), max(sales_days, 1))
    return max(_ceil_div(min_level + expected - available, pack_size), 1)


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
