from datetime import UTC, datetime, timedelta

import pytest

from supermarket.core.ids import uuid7
from supermarket.core.money import InvalidAmount
from supermarket.pricing.rules import PriceRow, RateRow, effective_price, parse_percent_bp, rate_at


@pytest.mark.parametrize(
    "text,expected",
    [
        ("7.25", 725),
        ("7,25", 725),
        ("7", 700),
        ("7.2", 720),
        ("0", 0),
        ("100", 10000),
        ("100.00", 10000),
    ],
)
def test_parse_percent_bp_accepts(text, expected):
    assert parse_percent_bp(text) == expected


@pytest.mark.parametrize(
    "bad",
    ["100.01", "-1", "7.255", "", "abc", ".5", "5.", "1e2", "   ", "1" * 5000, "7.2.5", "101"],
)
def test_parse_percent_bp_rejects(bad):
    with pytest.raises(InvalidAmount):
        parse_percent_bp(bad)


def test_rate_at_boundaries():
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = datetime(2026, 7, 1, tzinfo=UTC)
    rows = [RateRow(uuid7(), 1500, t0, t0), RateRow(uuid7(), 1000, t1, t0)]
    assert rate_at(rows, t0 - timedelta(seconds=1)) is None
    assert rate_at(rows, t1 - timedelta(microseconds=1)) == 1500
    assert rate_at(rows, t1) == 1000


def test_rate_at_tie_latest_created_wins():
    t = datetime(2026, 1, 1, tzinfo=UTC)
    assert (
        rate_at(
            [RateRow(uuid7(), 500, t, t), RateRow(uuid7(), 700, t, t + timedelta(seconds=1))], t
        )
        == 700
    )


def test_rate_at_empty():
    assert rate_at([], datetime(2026, 1, 1, tzinfo=UTC)) is None


def test_rate_at_full_tie_later_id_wins():
    t = datetime(2026, 1, 1, tzinfo=UTC)
    first, second = uuid7(), uuid7()
    assert second > first
    rows = [RateRow(second, 700, t, t), RateRow(first, 500, t, t)]
    assert rate_at(rows, t) == 700
    assert rate_at(rows[::-1], t) == 700


def T(d):
    return datetime(2026, 3, d, tzinfo=UTC)


def row(amount, f, to=None, c=None, cancelled=None):
    return PriceRow(uuid7(), amount, f, to, c or f, cancelled)


def test_latest_effective_from_wins():
    assert effective_price([row(300, T(1)), row(250, T(5))], T(6)).amount_minor == 250


def test_temporary_price_reverts_after_end():
    rows = [row(300, T(1)), row(200, T(10), to=T(17))]
    assert effective_price(rows, T(12)).amount_minor == 200
    assert effective_price(rows, T(17)).amount_minor == 300


def test_tie_latest_created_wins_and_cancelled_ignored():
    rows = [
        row(300, T(1), c=T(1)),
        row(310, T(1), c=T(2)),
        row(999, T(1), c=T(3), cancelled=T(3)),
    ]
    assert effective_price(rows, T(4)).amount_minor == 310


def test_price_not_yet_effective_and_empty():
    assert effective_price([row(300, T(5))], T(4)) is None
    assert effective_price([], T(4)) is None


def test_price_full_tie_later_id_wins():
    first, second = row(100, T(1), c=T(1)), row(200, T(1), c=T(1))
    assert second.id > first.id
    assert effective_price([second, first], T(2)).amount_minor == 200
    assert effective_price([first, second], T(2)).amount_minor == 200
