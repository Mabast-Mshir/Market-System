import pytest

from supermarket.catalogue import csv_io
from supermarket.catalogue.csv_io import (
    ExportRow,
    ProductRow,
    decode_csv_bytes,
    parse_product_csv,
    write_product_csv,
)
from supermarket.core.errors import ValidationFailed


def parse(text, exponent=2):
    return parse_product_csv(text, default_locale="en", currency_exponent=exponent)


def codes(parsed):
    return [(e.line, e.column, e.code) for e in parsed.errors]


def test_parses_excel_style_semicolon_bom_crlf_decimal_comma():
    data = (
        b"\xef\xbb\xbfsku;name;unit_type;tax_class;price;barcodes\r\n"
        b"A1;Milk 1L;each;STD;1,25;036000291452\r\n"
    )
    parsed = parse_product_csv(decode_csv_bytes(data), default_locale="en", currency_exponent=2)
    assert parsed.errors == []
    r = parsed.rows[0]
    assert (r.sku, r.names, r.price_minor, r.barcodes) == (
        "A1",
        {"en": "Milk 1L"},
        125,
        ["00036000291452"],
    )


def test_tab_delimiter_and_case_insensitive_trimmed_headers():
    parsed = parse(" SKU \t Name \tBrand\nA1\tMilk\tAcme\n")
    assert parsed.errors == []
    assert (parsed.rows[0].names, parsed.rows[0].brand) == ({"en": "Milk"}, "Acme")


def test_unknown_column_rejected():
    parsed = parse("sku,name,colour\nA1,Milk,red\n")
    assert codes(parsed) == [(1, "colour", "unknown_column")]


def test_sku_and_name_columns_required():
    assert codes(parse("sku,brand\nA1,x\n")) == [(1, "name", "missing_column")]
    assert codes(parse("name,brand\nMilk,x\n")) == [(1, "sku", "missing_column")]


def test_duplicate_sku_reported_on_later_line():
    parsed = parse("sku,name\nA1,Milk\n\nA2,Cream\na1,Again\n")
    assert codes(parsed) == [(5, "sku", "duplicate_sku")]  # blank lines count as physical lines


def test_duplicate_barcode_in_file_reported():
    text = "sku,name,barcodes\nA1,Milk,036000291452\nA2,Cream,0036000291452\n"
    assert codes(parse(text)) == [(3, "barcodes", "duplicate_barcode")]


def test_invalid_barcode_reported_with_line_and_column():
    parsed = parse("sku,name,barcodes\nA1,Milk,036000291453\n")
    assert codes(parsed) == [(2, "barcodes", "invalid_barcode")]


def test_extra_locale_columns():
    parsed = parse("sku,name,name:ar\nA1,Milk,حليب\nA2,Tea,\n")
    assert parsed.errors == []
    assert parsed.rows[0].names == {"en": "Milk", "ar": "حليب"}
    assert parsed.rows[1].names == {"en": "Tea"}


def test_non_utf8_rejected():
    with pytest.raises(ValidationFailed) as exc:
        decode_csv_bytes(b"sku,name\nA1,\xff\xfe\n")
    assert exc.value.code == "encoding"


def test_invalid_price_and_enum_values():
    parsed = parse("sku,name,price,unit_type,status\nA1,x,1.234,kg,gone\nA2,y,-1,EACH,Active\n")
    assert codes(parsed) == [
        (2, "price", "invalid_price"),
        (2, "unit_type", "invalid_value"),
        (2, "status", "invalid_value"),
        (3, "price", "invalid_price"),
    ]


def test_price_over_the_js_safe_integer_is_a_row_error():
    parsed = parse("sku,name,price\nA1,x,90071992547409.92\nA2,y,90071992547409.91\n")
    assert codes(parsed) == [(2, "price", "invalid_price")]


def test_missing_default_name_and_sku_are_errors():
    assert codes(parse("sku,name\nA1,\n,Milk\n")) == [
        (2, "name", "required"),
        (3, "sku", "required"),
    ]


def test_empty_and_header_only_files():
    assert codes(parse("")) == [(1, None, "empty_file")]
    assert codes(parse("\n\n")) == [(1, None, "empty_file")]
    assert codes(parse("sku,name\n")) == [(1, None, "no_rows")]


def test_nul_bytes_and_bad_quoting_never_raise():
    assert codes(parse("sku,name\nA1,Mi\x00lk\n")) == [(2, "name", "invalid_text")]
    bad = parse('sku,name\nA1,"Milk"x\nA2,Tea\n')
    assert [e.code for e in bad.errors] == ["malformed_csv"]
    assert [e.code for e in parse('sku,name\nA1,"Milk\n').errors] == ["malformed_csv"]


def test_too_many_cells_is_a_row_error():
    assert codes(parse("sku,name\nA1,Milk,extra\n")) == [(2, None, "column_count")]


def test_multiline_quoted_cell_uses_start_line():
    parsed = parse('sku,name\nA1,"two\nlines"\nA1,dup\n')
    assert codes(parsed) == [(4, "sku", "duplicate_sku")]


def test_more_than_200000_rows_is_an_error(monkeypatch):
    monkeypatch.setattr(csv_io, "MAX_ROWS", 3)
    parsed = parse("sku,name\nA1,a\nA2,b\nA3,c\nA4,d\n")
    assert codes(parsed) == [(5, None, "too_many_rows")]


def test_error_list_is_capped_at_1000():
    text = "sku,name,price\n" + "".join(f"A{i},x,bad\n" for i in range(1500))
    assert len(parse(text).errors) == 1000


def test_category_path_and_depth():
    parsed = parse("sku,name,category\nA1,x, Food > Dairy \nA2,y,a>b>c>d>e>f>g\nA3,z,a>>b\n")
    assert codes(parsed) == [
        (3, "category", "category_too_deep"),
        (4, "category", "invalid_category"),
    ]
    assert parsed.rows[0].category_path == ["Food", "Dairy"]


# ---- export and round trip ------------------------------------------------------------


def export(rows, locales=("en",)):
    return write_product_csv(rows, locales=list(locales), default_locale="en", currency_exponent=2)


def product_export_row(**kw):
    base = dict(
        sku="A1",
        names={"en": "Milk"},
        category_path=None,
        brand=None,
        unit_type="each",
        tax_class="STD",
        barcodes=[],
        price_minor=None,
        status="active",
    )
    return ExportRow(**(base | kw))


def test_round_trip_export_then_parse():
    rows = [
        product_export_row(
            names={"en": 'Milk, "fresh"', "ar": "حليب"},
            category_path=["Food", "Dairy"],
            brand="Acme",
            barcodes=["00036000291452", "SHELF-1"],
            plu="42",
            price_minor=1250,
        ),
        product_export_row(sku="A2", names={"en": "Tea"}, unit_type="weight", price_minor=0),
    ]
    text = export(rows, locales=["en", "ar"])
    assert text.splitlines()[0] == (
        "sku,name,name:ar,category,brand,unit_type,tax_class,barcodes,plu,price,status"
    )
    parsed = parse(text)
    assert parsed.errors == []
    assert parsed.rows == [
        ProductRow(
            2,
            "A1",
            {"en": 'Milk, "fresh"', "ar": "حليب"},
            ["Food", "Dairy"],
            "Acme",
            "each",
            "STD",
            ["00036000291452", "SHELF-1"],
            1250,
            "active",
            "42",
        ),
        ProductRow(3, "A2", {"en": "Tea"}, None, None, "weight", "STD", None, 0, "active"),
    ]


@pytest.mark.parametrize("lead", ["=", "+", "-", "@", "\t", "\r"])
def test_export_neutralises_formula_cells(lead):
    text = export([product_export_row(names={"en": f"{lead}cmd|x"}, brand=f"{lead}b")])
    import csv
    import io

    cells = list(csv.reader(io.StringIO(text, newline="")))[1]
    assert cells[1] == f"'{lead}cmd|x"
    assert cells[3] == f"'{lead}b"


@pytest.mark.parametrize("name", ["-50% off", "=1+1", "@home", "+44", "'=quoted", "plain", "it's"])
def test_formula_escape_round_trips_exactly(name):
    parsed = parse(export([product_export_row(names={"en": name})]))
    assert parsed.errors == []
    assert parsed.rows[0].names == {"en": name}


def test_import_unescapes_single_leading_quote_only_before_formula_char():
    parsed = parse("sku,name\nA1,'=SUM(1)\nA2,'plain\n")
    assert [r.names["en"] for r in parsed.rows] == ["=SUM(1)", "'plain"]
