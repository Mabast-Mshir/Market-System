import subprocess
import sys

import pytest

from supermarket.catalogue.barcodes import InvalidBarcode, gtin_check_digit
from supermarket.checkout.scale import (
    ScaleLayout,
    ScaleRead,
    normalise_plu,
    parse_layouts,
    read_scale_barcode,
)

WEIGHT = ScaleLayout(pattern="21IIIIIVVVVVC", value_kind="weight_g")
PRICE = ScaleLayout(pattern="22IIIIXVVVVVC", value_kind="price_minor")


def _ean(body12: str) -> str:
    return body12 + str(gtin_check_digit(body12))


def test_reads_weight_label():
    assert read_scale_barcode(_ean("210012301255"), [WEIGHT, PRICE]) == ScaleRead(
        "123", "weight_g", 1255
    )


def test_reads_price_label_and_normalised_form():
    code = _ean("220123904500")
    assert read_scale_barcode("0" + code, [WEIGHT, PRICE]) == ScaleRead("123", "price_minor", 4500)


def test_other_prefix_is_not_a_scale_label():
    assert read_scale_barcode("5901234123457", [WEIGHT]) is None
    assert read_scale_barcode("abc", [WEIGHT]) is None
    assert read_scale_barcode("12345", [WEIGHT]) is None


def test_bad_check_digit_raises():
    with pytest.raises(InvalidBarcode):
        read_scale_barcode("2100123012550", [WEIGHT])  # correct check digit is not 0


def test_value_scale_and_all_zero_item_code():
    layout = ScaleLayout("21IIIIIVVVVVC", "weight_g", value_scale=10)
    assert read_scale_barcode(_ean("210000000125"), [layout]) == ScaleRead("0", "weight_g", 1250)


def test_layout_validation():
    for bad in ["19IIIIIVVVVVC", "21IIIIIVVVVV", "21IVIVIVVVVVC", "21IIIIIIIVVVC"]:
        with pytest.raises(ValueError, match="layout_invalid"):
            parse_layouts([{"pattern": bad, "value_kind": "weight_g"}])
    for bad in [
        {"pattern": "21IIIIIVVVVVC", "value_kind": "bogus"},
        {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g", "value_scale": 0},
        {"value_kind": "weight_g"},
        {"pattern": "21IIIIIVVVVVC"},
        {"pattern": 123, "value_kind": "weight_g"},
        {"pattern": None, "value_kind": "weight_g"},
        {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g", "value_scale": "10"},
        {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g", "value_scale": 1.5},
        {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g", "value_scale": True},
        {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g", "value_scale": None},
        "21IIIIIVVVVVC",
        None,
    ]:
        with pytest.raises(ValueError, match="layout_invalid"):
            parse_layouts([bad])
    with pytest.raises(ValueError, match="layout_overlap"):
        parse_layouts(
            [
                {"pattern": "21IIIIIVVVVVC", "value_kind": "weight_g"},
                {"pattern": "21IIIIXVVVVVC", "value_kind": "price_minor"},
            ]
        )
    assert parse_layouts(
        [{"pattern": "22IIIIXVVVVVC", "value_kind": "price_minor", "value_scale": 10}]
    ) == [ScaleLayout("22IIIIXVVVVVC", "price_minor", 10)]


def test_normalise_plu():
    assert normalise_plu("00123") == "123"
    assert normalise_plu("000") == "0"
    for bad in ["", "1234567", "12a", "١٢٣", " 12"]:
        with pytest.raises(ValueError, match="plu_invalid"):
            normalise_plu(bad)


def test_scale_module_imports_no_framework_modules():
    code = (
        "import sys, supermarket.checkout.scale\n"
        "banned = ('sqlalchemy', 'fastapi', 'psycopg')\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in banned]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
