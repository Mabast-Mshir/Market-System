"""The pure loyalty rules: earning, the points a redemption costs, and reversal shares."""

import random

import pytest

from supermarket.customers.loyalty_rules import points_earned, points_for_amount, points_share


def test_points_earned_floor():
    # 1 point per 1.00 (100 minor)
    assert points_earned(0, 1, 100) == 0
    assert points_earned(99, 1, 100) == 0
    assert points_earned(100, 1, 100) == 1
    assert points_earned(1999, 1, 100) == 19
    # 3 points per 2.50
    assert points_earned(749, 3, 250) == 8  # 8.988 floors
    assert points_earned(750, 3, 250) == 9
    # nothing for a non-positive amount
    assert points_earned(-500, 1, 100) == 0


def test_points_for_amount_must_be_whole():
    # 100 points buy 1.00
    assert points_for_amount(100, 100, 100) == 100
    assert points_for_amount(37, 100, 100) == 37
    # 100 points buy 5.00: 1 point per 0.05
    assert points_for_amount(500, 100, 500) == 100
    assert points_for_amount(5, 100, 500) == 1
    for amount in (1, 4, 6, 333):
        with pytest.raises(ValueError, match="points_amount_invalid"):
            points_for_amount(amount, 100, 500)
    for amount in (0, -100):
        with pytest.raises(ValueError, match="points_amount_invalid"):
            points_for_amount(amount, 100, 100)


def test_points_share_never_exceeds_total():
    rng = random.Random(8)
    for _ in range(2000):
        total = rng.randint(0, 5000)
        eligible = rng.randint(1, 100_000)
        refunded = reversed_ = 0
        while refunded < eligible:
            refunding = rng.randint(1, eligible - refunded)
            share = points_share(total, eligible, refunded, refunding, reversed_)
            assert share >= 0
            refunded += refunding
            reversed_ += share
            assert reversed_ <= total
            # cumulative floor: what is reversed so far is the floor of the refunded share
            assert reversed_ == total * refunded // eligible
        assert reversed_ == total  # the whole sale back reverses every point
    # refunds past the eligible amount (cash rounding, other methods) reverse nothing more
    assert points_share(10, 100, 100, 50, 10) == 0
    assert points_share(10, 100, 90, 50, 9) == 1
    assert points_share(10, 0, 0, 50, 0) == 0
    assert points_share(0, 100, 0, 50, 0) == 0
