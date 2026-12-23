import random

import pytest

from supermarket.stock.costing import (
    MICRO,
    average_after_receipt,
    average_after_removal,
    unit_cost_micro,
    value_minor,
)


def cost(minor: int) -> int:
    """The unit cost of one piece bought for `minor`."""
    return unit_cost_micro(minor, 1)


def test_average_worked_examples():
    # 10 at 1.00 then 10 at 2.00 -> 1.50
    first = average_after_receipt(0, None, 10, cost(100))
    assert first == cost(100) == 100 * MICRO
    assert average_after_receipt(10, first, 10, cost(200)) == cost(150)
    # 3 at 1.00 then 7 at 1.10 -> 1.07
    assert average_after_receipt(3, cost(100), 7, cost(110)) == cost(107)
    # from -5, receive 10 at 2.00 -> 2.00, whatever the average was
    assert average_after_receipt(-5, cost(100), 10, cost(200)) == cost(200)
    assert average_after_receipt(0, cost(100), 10, cost(200)) == cost(200)
    # an unknown cost keeps the average, known or not
    assert average_after_receipt(10, cost(100), 10, None) == cost(100)
    assert average_after_receipt(-5, cost(100), 10, None) == cost(100)
    assert average_after_receipt(10, None, 10, None) is None
    # stock of unknown cost takes the first known cost
    assert average_after_receipt(10, None, 1, cost(200)) == cost(200)


def test_free_goods_are_a_known_cost_of_zero():
    assert average_after_receipt(10, cost(100), 10, 0) == cost(50)
    assert average_after_receipt(10, 0, 10, cost(100)) == cost(50)
    assert average_after_receipt(0, None, 10, 0) == 0


def test_average_rounds_half_up():
    assert average_after_receipt(1, 0, 1, 1) == 1
    assert average_after_receipt(2, 0, 1, 1) == 0


def test_weight_cost_per_gram():
    assert unit_cost_micro(1000, 1000) == 1_000_000  # 10.00 per 1,000 g


def test_unit_cost_rounds_half_up_and_checks_bounds():
    assert unit_cost_micro(100, 3) == 33_333_333
    assert unit_cost_micro(200, 3) == 66_666_667
    assert unit_cost_micro(0, 12) == 0
    assert unit_cost_micro(10**12, 1) == 10**18
    assert unit_cost_micro(1, 1_000_000) == 1
    for bad in (-1, 10**12 + 1):
        with pytest.raises(ValueError, match="^pack_cost_invalid$"):
            unit_cost_micro(bad, 1)
    for bad in (0, -1, 1_000_001):
        with pytest.raises(ValueError, match="^pack_size_invalid$"):
            unit_cost_micro(1, bad)


def test_removal_undoes_a_receipt():
    """The value put back is within 1 micro per unit that the rounded average covered."""
    rng = random.Random(4)
    for _ in range(5000):
        balance, received = rng.randint(1, 10_000), rng.randint(1, 10_000)
        average, unit = rng.randint(0, 10**10), rng.randint(0, 10**10)
        after = average_after_receipt(balance, average, received, unit)
        back = average_after_removal(balance + received, after, received, unit)
        # Rounding a near-zero average can take the result below 0, where the average is kept.
        if balance * average >= balance + received:
            assert abs(back - average) * balance <= balance + received
        else:
            assert back >= 0


def test_removal_near_zero_never_goes_negative():
    """3 free units, then 2 at 1 micro: the average rounds to 0, so taking the 2 back out would
    leave a value of -2. The average is kept instead."""
    after = average_after_receipt(3, 0, 2, 1)
    assert after == 0
    back = average_after_removal(5, after, 2, 1)
    assert back is not None and back >= 0
    assert back == 0


def test_removal_keeps_the_average_when_it_cannot_be_undone():
    assert average_after_removal(20, cost(150), 10, cost(200)) == cost(100)
    assert average_after_removal(10, cost(150), 10, cost(200)) == cost(150)  # nothing left
    assert average_after_removal(5, cost(150), 10, cost(200)) == cost(150)  # below zero
    assert average_after_removal(20, cost(100), 10, cost(300)) == cost(100)  # negative result
    assert average_after_removal(20, cost(100), 10, cost(200)) == 0  # exactly zero is a cost
    assert average_after_removal(20, cost(150), 10, None) == cost(150)
    assert average_after_removal(20, None, 10, cost(200)) is None


def test_value_minor():
    assert value_minor(10, cost(150)) == 1500
    assert value_minor(3, 33_333_333) == 100  # 99.999999
    assert value_minor(1, 500_000) == 1  # half up
    assert value_minor(10, None) is None
    assert value_minor(0, cost(150)) == value_minor(-4, cost(150)) == 0
    assert value_minor(0, None) == 0
