from datetime import UTC, datetime, timedelta

import pytest

from supermarket.core.money import InvalidAmount
from supermarket.pricing.rules import RateRow, parse_percent_bp, rate_at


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
    rows = [RateRow(1500, t0, t0), RateRow(1000, t1, t0)]
    assert rate_at(rows, t0 - timedelta(seconds=1)) is None
    assert rate_at(rows, t1 - timedelta(microseconds=1)) == 1500
    assert rate_at(rows, t1) == 1000


def test_rate_at_tie_latest_created_wins():
    t = datetime(2026, 1, 1, tzinfo=UTC)
    assert rate_at([RateRow(500, t, t), RateRow(700, t, t + timedelta(seconds=1))], t) == 700


def test_rate_at_empty():
    assert rate_at([], datetime(2026, 1, 1, tzinfo=UTC)) is None
