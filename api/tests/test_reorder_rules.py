"""How many packs to suggest, worked out by hand."""

import pytest

from supermarket.purchasing import orders
from supermarket.purchasing.reorder_rules import PACKS_MAX, packs_needed, suggest


@pytest.mark.parametrize(
    ("why", "figures", "packs"),
    [
        # available, min, reorder level, sold, days, lead, cover, pack
        # rate 10 a day for 3 + 7 days = 100; 20 + 100 - 30 = 90; 90 / 12 = 7.5
        ("at the reorder level exactly", (30, 20, 30, 280, 28, 3, 7, 12), 8),
        ("one above the reorder level", (31, 20, 30, 280, 28, 3, 7, 12), 0),
        # 20 + 100 - 5 = 115; 115 / 12 = 9.6
        ("below the minimum", (5, 20, 30, 280, 28, 3, 7, 12), 10),
        ("an exact number of packs", (24, 20, 30, 280, 28, 3, 7, 12), 8),  # 96
        ("one unit more than whole packs", (23, 20, 30, 280, 28, 3, 7, 12), 9),  # 97
        # 20 + 0 - 8 = 12
        ("no sales: up to the minimum", (8, 20, 30, 0, 28, 3, 7, 6), 2),
        ("no sales, between the levels", (25, 20, 30, 0, 28, 3, 7, 6), 1),  # needs -5
        ("no sales, at the minimum", (20, 20, 30, 0, 28, 3, 7, 6), 1),  # needs 0
        # 50 * 372 / 28 = 664.3, so 665; 10 + 665 - 10 = 665; 665 / 24 = 27.7
        ("a long lead time", (10, 10, 40, 50, 28, 365, 7, 24), 28),
        # 9 * 8 / 1 = 72; 5 + 72 - 0 = 77; 77 / 10 = 7.7
        ("one summarised day", (0, 5, 10, 9, 1, 1, 7, 10), 8),
        ("no summarised day", (0, 5, 10, 0, 0, 1, 7, 10), 1),
        # 2 * 8 / 28 = 0.57, so 1; 3 + 1 - 2 = 2
        ("a pack larger than the need", (2, 3, 5, 2, 28, 1, 7, 1000), 1),
        # 20 + 100 + 15 = 135; 135 / 12 = 11.25
        ("negative stock", (-15, 20, 30, 280, 28, 3, 7, 12), 12),
        ("more returned than sold", (0, 5, 10, -6, 28, 3, 7, 5), 1),
        # 1 * 10 / 3 = 3.33, so 4; 0 + 4 - 0 = 4
        ("a part of a unit counts whole", (0, 0, 0, 1, 3, 3, 7, 1), 4),
        ("the most an order line holds", (0, 100_000, 100_000, 0, 28, 1, 7, 1), 100_000),
        ("more than an order line holds", (0, 100_001, 100_001, 0, 28, 1, 7, 1), 100_000),
    ],
)
def test_suggest_worked_examples(why, figures, packs):
    assert suggest(*figures) == packs, why


def test_packs_needed_has_no_limit():
    """What was needed says whether the suggestion was capped. Beyond what a float holds."""
    assert packs_needed(0, 0, 0, 10**16 + 1, 1, 0, 1, 1) == 10**16 + 1
    assert packs_needed(1, 0, 0, 10**16 + 1, 1, 0, 1, 1) == 0
    assert PACKS_MAX == orders.PACKS_MAX
