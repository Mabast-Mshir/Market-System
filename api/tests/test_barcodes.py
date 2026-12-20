import inspect

import pytest
from hypothesis import given
from hypothesis import strategies as st

from supermarket.catalogue import barcodes
from supermarket.catalogue.barcodes import (
    InvalidBarcode,
    display_barcode,
    gtin_check_digit,
    normalise_barcode,
)


def test_upc_and_ean_forms_normalise_equal():
    assert (
        normalise_barcode("036000291452") == normalise_barcode("0036000291452") == "00036000291452"
    )


def test_ean8_and_internal_codes():
    assert normalise_barcode("96385074") == "00000096385074"
    assert normalise_barcode(" abc-12 ") == "ABC-12"
    assert normalise_barcode("123456") == "123456"


def test_gtin14_accepted_as_is():
    assert normalise_barcode("15901234123454") == "15901234123454"


def test_check_digit_values():
    assert gtin_check_digit("03600029145") == 2
    assert gtin_check_digit("590123412345") == 7
    assert gtin_check_digit("9638507") == 4


@pytest.mark.parametrize(
    "raw,reason",
    [
        ("5901234123458", "check_digit"),
        ("12 34", "format"),
        ("", "format"),
        ("   ", "format"),
        ("١٢٣٤", "format"),
        ("A" * 33, "format"),
        ("ab_c", "format"),
        ("12\n34", "format"),
    ],
)
def test_invalid_barcodes(raw, reason):
    with pytest.raises(InvalidBarcode) as e:
        normalise_barcode(raw)
    assert e.value.reason == reason


def test_arabic_digits_with_gtin_length_rejected():
    with pytest.raises(InvalidBarcode) as e:
        normalise_barcode("٠٣٦٠٠٠٢٩١٤٥٢")
    assert e.value.reason == "format"


def test_display_forms():
    assert display_barcode("00000096385074") == "96385074"
    assert display_barcode("00036000291452") == "0036000291452"
    assert display_barcode("15901234123454") == "15901234123454"
    assert display_barcode("ABC-12") == "ABC-12"
    assert display_barcode("123456") == "123456"


@given(st.from_regex(r"\A[0-9]{12}\Z"))
def test_display_round_trips(body):
    code = body + str(gtin_check_digit(body))
    assert normalise_barcode(display_barcode(normalise_barcode(code))) == normalise_barcode(code)


def test_rules_module_is_pure():
    source = inspect.getsource(barcodes)
    for forbidden in ("sqlalchemy", "fastapi", "psycopg"):
        assert forbidden not in source
