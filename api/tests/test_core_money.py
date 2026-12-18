import pytest
from hypothesis import given
from hypothesis import strategies as st

from supermarket.core.money import InvalidAmount, format_amount, parse_amount


@pytest.mark.parametrize(
    "text,exp,expected",
    [
        ("12.50", 2, 1250),
        ("12,5", 2, 1250),
        ("12", 2, 1200),
        (" 0 ", 2, 0),
        ("1500", 0, 1500),
        ("1500.00", 0, 1500),
        ("1.250", 3, 1250),
        ("١٢٫٥٠", 2, 1250),
    ],
)
def test_parse_amount_accepts(text, exp, expected):
    assert parse_amount(text, exp) == expected


@pytest.mark.parametrize(
    "text,exp",
    [
        ("", 2),
        ("   ", 2),
        (".", 2),
        (".5", 2),
        ("5.", 2),
        (".0", 0),
        (".00", 0),
        ("1" * 19, 0),
        ("1" * 5000, 2),
        ("-1", 2),
        ("+1", 2),
        ("1,234.50", 2),
        ("12.505", 2),
        ("12.5", 0),
        ("abc", 2),
        ("1e3", 2),
        ("1 000", 2),
        ("1..2", 2),
        ("١٬٢٣٤", 2),  # U+066C Arabic thousands separator
        ("1²", 2),  # superscript two is not a decimal digit
    ],
)
def test_parse_amount_rejects(text, exp):
    with pytest.raises(InvalidAmount):
        parse_amount(text, exp)


def test_parse_amount_accepts_18_digits():
    assert parse_amount("9" * 18, 0) == 10**18 - 1


@given(st.integers(min_value=0, max_value=10**15), st.sampled_from([0, 2, 3]))
def test_format_parse_round_trip(n, exp):
    assert parse_amount(format_amount(n, exp), exp) == n


def test_format_amount_examples():
    assert format_amount(1250, 2) == "12.50"
    assert format_amount(5, 2) == "0.05"
    assert format_amount(1500, 0) == "1500"
    assert format_amount(1, 3) == "0.001"


@pytest.mark.parametrize(
    "text,exp",
    [("9" * 18, 2), ("9" * 18, 3), ("9" * 17 + ".9", 2), ("9" * 17, 2)],
)
def test_parse_amount_rejects_values_over_bigint(text, exp):
    with pytest.raises(InvalidAmount):
        parse_amount(text, exp)


@pytest.mark.parametrize(
    "text,exp,expected",
    [
        ("9" * 18, 0, 10**18 - 1),
        ("9" * 16 + ".99", 2, 10**18 - 1),
        ("9" * 15 + ".999", 3, 10**18 - 1),
        ("9223372036854775", 3, 9223372036854775000),
    ],
)
def test_parse_amount_accepts_up_to_bigint(text, exp, expected):
    assert parse_amount(text, exp) == expected <= 2**63 - 1
