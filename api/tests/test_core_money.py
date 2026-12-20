import pytest
from hypothesis import given
from hypothesis import strategies as st

from supermarket.core.money import MAX_AMOUNT_MINOR, InvalidAmount, format_amount, parse_amount


@pytest.mark.parametrize(
    "text,exp,expected",
    [
        ("12.50", 2, 1250),
        ("12,5", 2, 1250),
        ("12", 2, 1200),
        (" 0 ", 2, 0),
        ("1500", 0, 1500),
        ("1.250", 3, 1250),
        ("1,25", 3, 1250),
        ("1500", 3, 1500000),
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
        # R37a: no trailing-zero allowance -- thousands formatting must not shrink amounts
        ("1,000", 0),
        ("250,000", 0),
        ("1.000", 0),
        ("1500.00", 0),
        ("1,000", 2),
        ("12.500", 2),
        ("1.2500", 3),
        ("250,000", 2),
    ],
)
def test_parse_amount_rejects(text, exp):
    with pytest.raises(InvalidAmount):
        parse_amount(text, exp)


def test_parse_amount_accepts_15_digits_within_the_cap():
    assert parse_amount("9" * 15, 0) == 10**15 - 1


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
    [
        ("9" * 18, 2),
        ("9" * 18, 3),
        ("9" * 17 + ".9", 2),
        ("9" * 17, 2),
        ("9007199254740992", 0),  # 2**53
        ("90071992547409.92", 2),
        ("9007199254740.992", 3),
    ],
)
def test_parse_amount_rejects_values_over_the_js_safe_integer(text, exp):
    with pytest.raises(InvalidAmount):
        parse_amount(text, exp)


@pytest.mark.parametrize(
    "text,exp,expected",
    [
        ("9007199254740991", 0, 2**53 - 1),
        ("90071992547409.91", 2, 2**53 - 1),
        ("9007199254740.991", 3, 2**53 - 1),
        ("0", 2, 0),
    ],
)
def test_parse_amount_accepts_up_to_2_pow_53_minus_1(text, exp, expected):
    assert parse_amount(text, exp) == expected
    assert MAX_AMOUNT_MINOR == 2**53 - 1
