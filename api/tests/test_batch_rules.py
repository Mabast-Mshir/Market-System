"""Which batches stock going out is drawn from (pure)."""

import random
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

from supermarket.stock.batch_rules import OpenBatch, draw

T0 = datetime(2026, 12, 1, 8, tzinfo=UTC)
D0 = date(2027, 1, 1)


def batch(n: int, remaining: int, *, expiry: int = 0, received: int = 0) -> OpenBatch:
    return OpenBatch(
        UUID(int=n), D0 + timedelta(days=expiry), T0 + timedelta(hours=received), remaining
    )


def drawn(batches, quantity, first=None):
    named = None if first is None else UUID(int=first)
    return [(b.int, q) for b, q in draw(batches, quantity, first=named)]


def test_fefo_order_and_ties():
    batches = [
        batch(9, 1, expiry=5),
        batch(4, 1, expiry=1, received=2),
        batch(3, 1, expiry=1, received=1),
        batch(2, 1, expiry=1, received=1),
        batch(8, 1, expiry=0, received=9),
    ]
    # earliest expiry, then oldest receipt, then id
    assert drawn(batches, 5) == [(8, 1), (2, 1), (3, 1), (4, 1), (9, 1)]
    assert drawn(batches, 2) == [(8, 1), (2, 1)]


def test_draw_stops_when_covered_and_when_batches_run_out():
    batches = [batch(1, 3), batch(2, 4, expiry=1)]
    assert drawn(batches, 2) == [(1, 2)]
    assert drawn(batches, 3) == [(1, 3)]
    assert drawn(batches, 5) == [(1, 3), (2, 2)]
    assert drawn(batches, 100) == [(1, 3), (2, 4)]  # the rest has no known batch
    assert drawn([], 5) == []


def test_named_batch_first_then_fefo():
    batches = [batch(1, 2), batch(2, 2, expiry=1), batch(3, 2, expiry=2)]
    assert drawn(batches, 1, first=3) == [(3, 1)]
    assert drawn(batches, 5, first=3) == [(3, 2), (1, 2), (2, 1)]
    # an empty or unknown named batch falls through to the usual order
    assert drawn([*batches, batch(4, 0)], 3, first=4) == [(1, 2), (2, 1)]
    assert drawn(batches, 3, first=99) == [(1, 2), (2, 1)]


def test_draw_refuses_a_negative_quantity():
    assert drawn([batch(1, 2)], 0) == []
    with pytest.raises(ValueError):
        draw([batch(1, 2)], -1, first=None)


def test_draw_takes_all_it_can_and_never_too_much():
    rng = random.Random(2)
    for _ in range(500):
        batches = [
            batch(n, rng.randint(0, 5), expiry=rng.randint(0, 3), received=rng.randint(0, 2))
            for n in range(rng.randint(0, 6))
        ]
        quantity = rng.randint(0, 25)
        result = draw(batches, quantity, first=UUID(int=rng.randint(0, 6)))
        remaining = {b.id: b.remaining for b in batches}
        assert len({b for b, _ in result}) == len(result)
        assert all(0 < q <= remaining[b] for b, q in result)
        assert sum(q for _, q in result) == min(quantity, sum(remaining.values()))
