import pytest

from supermarket.stock.costing import (
    MICRO,
    Receipt,
    average_after_receipt,
    replay,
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


def test_replay_worked_examples():
    # 100 at 1.00; 10 typed at 100.00 are really 1.00; 10 sold
    assert replay(100, cost(100), [Receipt(10, cost(10_000), -10)]).average == cost(1000)
    assert replay(100, cost(100), [Receipt(10, cost(100), -10)]) == (
        [(100, cost(100))],
        100,
        cost(100),
    )
    # a later delivery, and stock below zero in between, where the average starts again
    assert replay(0, None, [Receipt(10, cost(50), -12), Receipt(6, cost(80), 0)]) == (
        [(0, None), (-2, cost(50))],
        4,
        cost(80),
    )
    # an unknown cost joins at the average; goods that never came change nothing
    assert replay(10, cost(30), [Receipt(5, None, 0), Receipt(0, cost(99), -1)]) == (
        [(10, cost(30)), (15, cost(30))],
        14,
        cost(30),
    )
    assert replay(-4, cost(30), [Receipt(0, cost(99), 0)]).average == cost(30)
    assert replay(7, None, []) == ([], 7, None)


def test_replay_uses_a_cost_found_by_a_count_only_while_none_is_known():
    # 10 came at an unknown cost, a count found 2 more and the supplier's 40; then 12 at 60
    history = [Receipt(10, None, 2, cost(40)), Receipt(12, cost(60), 0, cost(99))]
    assert replay(0, None, history) == ([(0, None), (12, cost(40))], 24, cost(50))
    # had the 10 been known to cost 50, the count would have found that
    history[0] = Receipt(10, cost(50), 2, cost(40))
    assert replay(0, None, history).average == cost(55)
    assert replay(0, None, [Receipt(0, cost(9), 3, cost(40))]).average == cost(40)


def test_value_minor():
    assert value_minor(10, cost(150)) == 1500
    assert value_minor(3, 33_333_333) == 100  # 99.999999
    assert value_minor(1, 500_000) == 1  # half up
    assert value_minor(10, None) is None
    assert value_minor(0, cost(150)) == value_minor(-4, cost(150)) == 0
    assert value_minor(0, None) == 0
