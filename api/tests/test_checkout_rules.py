import subprocess
import sys
from datetime import UTC, date, datetime, time

import pytest

from supermarket.checkout.rules import (
    Rounding,
    Settlement,
    TaxedLine,
    TenderError,
    TenderIn,
    basket_totals,
    business_day,
    business_day_end,
    cash_due,
    clean_reference,
    count_total,
    divide_round,
    line_amount,
    line_tax,
    refund_share,
    settle,
)


def test_divide_round_half_up_and_half_even():
    assert divide_round(5, 2) == 3 and divide_round(-5, 2) == -3
    assert (
        divide_round(5, 2, Rounding.HALF_EVEN) == 2 and divide_round(7, 2, Rounding.HALF_EVEN) == 4
    )
    assert (
        divide_round(-5, 2, Rounding.HALF_EVEN) == -2
        and divide_round(-7, 2, Rounding.HALF_EVEN) == -4
    )
    assert divide_round(10**15 + 1, 2) == 5 * 10**14 + 1  # no float loss
    assert divide_round(7, 3) == 2 and divide_round(-7, 3) == -2 and divide_round(0, 3) == 0
    with pytest.raises(ValueError):
        divide_round(1, 0)


def test_weight_line_amount_rounds_once():
    # 0.755 kg at 12.99/kg = 9.80745 -> 981 (exponent 2)
    assert (
        line_amount(unit_type="weight", quantity=755, unit_price_minor=1299, mode=Rounding.HALF_UP)
        == 981
    )
    assert (
        line_amount(unit_type="each", quantity=3, unit_price_minor=250, mode=Rounding.HALF_UP)
        == 750
    )


def test_inclusive_and_exclusive_tax():
    assert (
        line_tax(amount_minor=1150, rate_bp=1500, prices_include_tax=True, mode=Rounding.HALF_UP)
        == 150
    )
    assert (
        line_tax(amount_minor=1000, rate_bp=1500, prices_include_tax=False, mode=Rounding.HALF_UP)
        == 150
    )


def test_totals_tax_per_line_then_summed_with_bands():
    t = basket_totals(
        [TaxedLine(333, 1500), TaxedLine(333, 1500), TaxedLine(500, 0)],
        prices_include_tax=True,
        mode=Rounding.HALF_UP,
    )
    assert t.tax_minor == 43 + 43 and t.total_minor == 1166
    assert [b.rate_bp for b in t.bands] == [0, 1500]
    assert [(b.amount_minor, b.tax_minor) for b in t.bands] == [(500, 0), (666, 86)]


def test_totals_exclusive_adds_tax():
    t = basket_totals([TaxedLine(1000, 1500)], prices_include_tax=False, mode=Rounding.HALF_UP)
    assert (t.amount_minor, t.tax_minor, t.total_minor) == (1000, 150, 1150)


def test_cash_due_rounds_to_increment_iqd():
    assert (
        cash_due(1130, 250) == 1250 and cash_due(1124, 250) == 1000 and cash_due(1125, 250) == 1250
    )
    assert cash_due(1130, 1) == 1130


def test_settle_split_tender_with_change_and_rounding():
    s = settle(1130, [TenderIn("card", False, 500), TenderIn("cash", True, 1000)], 250)
    assert (s.non_cash_minor, s.cash_applied_minor, s.change_minor, s.rounding_minor) == (
        500,
        750,
        250,
        120,
    )
    assert s.cash_tendered_minor == 1000


def test_settle_exact_card_only():
    s = settle(100, [TenderIn("card", False, 100)], 250)
    assert (s.cash_applied_minor, s.change_minor, s.rounding_minor) == (0, 0, 0)


def test_settle_nothing_due_needs_no_tender():
    assert settle(0, [], 250) == Settlement(0, 0, 0, 0, 0)
    for tender, code in [
        (TenderIn("cash", True, 100), "overpaid"),
        (TenderIn("card", False, 1), "non_cash_over_total"),
    ]:
        with pytest.raises(TenderError) as e:
            settle(0, [tender], 1)
        assert e.value.code == code


def test_settle_refusals():
    for total, tenders, code in [
        (100, [], "no_tenders"),
        (1, [], "no_tenders"),
        (100, [TenderIn("card", False, 150)], "non_cash_over_total"),
        (100, [TenderIn("cash", True, 50)], "underpaid"),
        (100, [TenderIn("card", False, 100), TenderIn("cash", True, 10)], "overpaid"),
        (100, [TenderIn("cash", True, 0)], "non_positive"),
    ]:
        with pytest.raises(TenderError) as e:
            settle(total, tenders, 1)
        assert e.value.code == code


def test_refund_shares_sum_exactly_to_line_total():
    done_qty = done_minor = 0
    for _ in range(3):
        share = refund_share(
            line_amount_minor=1000,
            line_quantity=3,
            returned_before=done_qty,
            refunded_before_minor=done_minor,
            returning=1,
        )
        done_qty, done_minor = done_qty + 1, done_minor + share
    assert done_minor == 1000
    with pytest.raises(ValueError, match="over_return"):
        refund_share(
            line_amount_minor=1000,
            line_quantity=3,
            returned_before=3,
            refunded_before_minor=1000,
            returning=1,
        )


def test_business_day_before_cutoff_is_previous_day():
    at = datetime(2026, 3, 10, 22, 30, tzinfo=UTC)  # 01:30 next day in Asia/Baghdad (UTC+3)
    assert business_day(at, "Asia/Baghdad", time(4, 0)) == date(2026, 3, 10)
    assert business_day_end(date(2026, 3, 10), "Asia/Baghdad", time(4, 0)) == datetime(
        2026, 3, 11, 1, 0, tzinfo=UTC
    )
    after = datetime(2026, 3, 11, 1, 0, tzinfo=UTC)  # 04:00 local: new day
    assert business_day(after, "Asia/Baghdad", time(4, 0)) == date(2026, 3, 11)


def test_business_day_end_across_dst_change():
    # Europe/London springs forward 2026-03-29 01:00 UTC; the day ending at 04:00 local is 03:00 UTC
    assert business_day_end(date(2026, 3, 28), "Europe/London", time(4, 0)) == datetime(
        2026, 3, 29, 3, 0, tzinfo=UTC
    )


def test_reference_that_is_a_card_number_is_refused():
    for pan in ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111"]:
        with pytest.raises(ValueError, match="card_number"):
            clean_reference(pan)
    assert clean_reference(" 123456 ") == "123456"
    assert clean_reference("123456789012") == "123456789012"  # 12 digits: too short for a card
    # the run-based detector: any 13-19 digit stretch that passes Luhn is refused, so a longer
    # digit run that hides one (4111111111111112 holds 1111111111112) is refused too
    with pytest.raises(ValueError, match="card_number"):
        clean_reference("4111111111111112")


def test_reference_invalid():
    for bad in ["", "   ", "x" * 41, "ab\x00c", "a\nb"]:
        with pytest.raises(ValueError, match="reference_invalid"):
            clean_reference(bad)


def test_count_total():
    assert count_total({25000: 2, 250: 3}, [25000, 250]) == 50750
    with pytest.raises(ValueError, match="unknown_denomination"):
        count_total({7: 1}, [25000])
    with pytest.raises(ValueError, match="negative_count"):
        count_total({250: -1}, [250])


def test_rules_module_imports_no_framework_modules():
    code = (
        "import sys, supermarket.checkout.rules\n"
        "banned = ('sqlalchemy', 'fastapi', 'psycopg')\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in banned]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_card_only_short_by_rounding_is_underpaid():
    with pytest.raises(TenderError) as e:
        settle(1130, [TenderIn("card", False, 1010)], 250)
    assert e.value.code == "underpaid"


def test_cash_rounding_only_with_cash_tender():
    s = settle(1130, [TenderIn("card", False, 880), TenderIn("cash", True, 250)], 250)
    assert (s.cash_applied_minor, s.rounding_minor, s.change_minor) == (250, 0, 0)
    with pytest.raises(TenderError) as e:
        settle(1130, [TenderIn("card", False, 1010), TenderIn("cash", True, 250)], 250)
    assert e.value.code == "overpaid"
