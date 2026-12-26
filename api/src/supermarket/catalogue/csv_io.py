"""Product CSV rules: parsing, validation of the file itself, and export. Pure rules module.

Spreadsheet formula injection (R11): on export a cell that starts with one of ``= + - @``, a tab or
a carriage return is written with a leading ``'``; on import a value that starts with ``'``
followed by one of those characters loses that single ``'``, so an export imports back exactly.
"""

import csv
import io
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from supermarket.catalogue.barcodes import InvalidBarcode, display_barcode, normalise_barcode
from supermarket.checkout.scale import normalise_plu
from supermarket.core.errors import ValidationFailed
from supermarket.core.money import InvalidAmount, format_amount, parse_amount

MAX_ROWS = 200_000
MAX_ERRORS = 1000
MAX_CATEGORY_DEPTH = 6
UNIT_TYPES = frozenset({"each", "weight"})
STATUSES = frozenset({"active", "discontinued"})
_FIXED_HEADERS = (
    "category",
    "brand",
    "unit_type",
    "tax_class",
    "barcodes",
    "plu",
    "price",
    "status",
)
_LOCALE = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")  # same rule as the catalogue service
_DELIMITERS = (",", ";", "\t")


@dataclass(frozen=True)
class RowError:
    line: int
    column: str | None
    code: str
    message: str


@dataclass
class ProductRow:
    line: int
    sku: str
    names: dict[str, str]
    category_path: list[str] | None = None
    brand: str | None = None
    unit_type: str | None = None
    tax_class: str | None = None
    barcodes: list[str] | None = None
    price_minor: int | None = None
    status: str | None = None
    plu: str | None = None


@dataclass
class ParsedFile:
    rows: list[ProductRow] = field(default_factory=list)
    errors: list[RowError] = field(default_factory=list)
    row_count: int = 0  # data rows seen, including those that had errors


@dataclass
class ExportRow:
    sku: str
    names: dict[str, str]
    category_path: list[str] | None
    brand: str | None
    unit_type: str
    tax_class: str
    barcodes: list[str]
    price_minor: int | None
    status: str
    plu: str | None = None


def decode_csv_bytes(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationFailed("The file is not valid UTF-8", code="encoding") from exc


_QUOTED_FORMULA = re.compile(r"'*[=+\-@\t\r]")


def unescape_cell(value: str) -> str:
    # "'" + formula character -> drop one "'" (a value that itself began with "'" was escaped too)
    if value.startswith("'") and _QUOTED_FORMULA.match(value, 1):
        return value[1:]
    return value


def escape_cell(value: str) -> str:
    return "'" + value if _QUOTED_FORMULA.match(value) else value


def _sniff_delimiter(text: str) -> str:
    header = text.split("\n", 1)[0]
    best = max(_DELIMITERS, key=lambda d: (header.count(d), d == ","))
    return best if header.count(best) else ","


class MalformedCsv(Exception):
    def __init__(self, line: int, message: str) -> None:
        super().__init__(message)
        self.line = line


def iter_records(text: str) -> Iterator[tuple[int, list[str]]]:
    """(first line number, cells) of every non-blank record; the header decides the delimiter."""
    reader = csv.reader(
        io.StringIO(text, newline=""), delimiter=_sniff_delimiter(text), strict=True
    )
    last_line = 0
    try:
        for cells in reader:
            line = last_line + 1
            last_line = reader.line_num
            if cells and any(c.strip() for c in cells):
                yield line, cells
    except csv.Error as exc:
        raise MalformedCsv(reader.line_num or 1, f"Malformed CSV: {exc}") from exc


@dataclass
class _Seen:
    skus: set[str] = field(default_factory=set)
    barcodes: set[str] = field(default_factory=set)
    plus: dict[str, int] = field(default_factory=dict)  # normalised PLU -> first line


class ErrorList:
    def __init__(self) -> None:
        self.items: list[RowError] = []
        self.total = 0

    def add(self, line: int, column: str | None, code: str, message: str) -> None:
        self.total += 1
        if len(self.items) < MAX_ERRORS:
            self.items.append(RowError(line, column, code, message))

    @property
    def full(self) -> bool:
        return len(self.items) >= MAX_ERRORS


def read_table(
    data: bytes,
    errors: ErrorList,
    *,
    columns: Collection[str],
    required: Sequence[str],
    max_rows: int,
    forbidden: Mapping[str, str] | None = None,
) -> tuple[list[tuple[int, dict[str, str]]], int]:
    """The data rows as {column: cell} with their line numbers, and how many rows were seen.
    A column in `forbidden` (column: why) is refused if the file has it."""
    text = decode_csv_bytes(data)
    rows: list[tuple[int, dict[str, str]]] = []
    keys: list[str] | None = None
    count = 0
    try:
        for line, cells in iter_records(text):
            if keys is None:
                keys = [c.strip().lower() for c in cells]
                if not _check_header(keys, line, errors, columns, required, forbidden or {}):
                    return [], 0
                continue
            if count >= max_rows:
                errors.add(line, None, "too_many_rows", f"More than {max_rows} rows")
                break
            count += 1
            if len(cells) > len(keys):
                message = f"{len(cells)} cells but {len(keys)} columns"
                errors.add(line, None, "column_count", message)
                continue
            values: dict[str, str] = {}
            for key, raw in zip(keys, cells + [""] * (len(keys) - len(cells)), strict=True):
                if "\x00" in raw:
                    errors.add(line, key, "invalid_text", "Cell contains an invalid character")
                    break
                values[key] = unescape_cell(raw.strip())
            else:
                rows.append((line, values))
    except MalformedCsv as exc:
        errors.add(exc.line, None, "malformed_csv", str(exc))
    else:
        if keys is None:
            errors.add(1, None, "empty_file", "The file is empty")
        elif count == 0:
            errors.add(1, None, "no_rows", "The file has a header but no rows")
    return rows, count


def _check_header(
    keys: list[str],
    line: int,
    errors: ErrorList,
    columns: Collection[str],
    required: Sequence[str],
    forbidden: Mapping[str, str],
) -> bool:
    before = errors.total
    for i, key in enumerate(keys):
        if key not in columns:
            errors.add(line, key[:40], "unknown_column", f"Unknown column {key[:40]!r}")
        elif key in keys[:i]:
            errors.add(line, key, "duplicate_column", f"Column {key!r} appears twice")
        elif key in forbidden:
            errors.add(line, key, "forbidden_column", forbidden[key])
    for key in required:
        if key not in keys:
            errors.add(line, key, "missing_column", f"Column {key} is required")
    return errors.total == before


def _parse_header(
    cells: list[str], line: int, default_locale: str, errors: ErrorList
) -> list[str] | None:
    """Column keys: 'sku', 'name:<locale>', or a fixed header. None when the header is unusable."""
    keys: list[str] = []
    ok = True
    for raw in cells:
        cell = raw.strip()
        lowered = cell.lower()
        if lowered == "name":
            key = f"name:{default_locale}"
        elif lowered.startswith("name:"):
            locale = cell[5:].strip()
            if locale.lower() == default_locale.lower():
                locale = default_locale
            if len(locale) > 35 or not _LOCALE.fullmatch(locale):
                errors.add(
                    line, cell[:40], "unknown_column", f"Invalid locale in column {cell[:40]!r}"
                )
                ok = False
                continue
            key = f"name:{locale}"
        elif lowered == "sku" or lowered in _FIXED_HEADERS:
            key = lowered
        else:
            errors.add(line, cell[:40], "unknown_column", f"Unknown column {cell[:40]!r}")
            ok = False
            continue
        if key in keys:
            errors.add(line, cell[:40], "duplicate_column", f"Column {cell[:40]!r} appears twice")
            ok = False
        keys.append(key)
    for required, key in (("sku", "sku"), ("name", f"name:{default_locale}")):
        if key not in keys:
            errors.add(line, required, "missing_column", f"Column {required} is required")
            ok = False
    return keys if ok else None


def parse_product_csv(text: str, *, default_locale: str, currency_exponent: int) -> ParsedFile:
    parsed = ParsedFile()
    errors = ErrorList()
    keys: list[str] | None = None
    header_seen = False
    seen = _Seen()
    try:
        for line, cells in iter_records(text):
            if not header_seen:
                header_seen = True
                keys = _parse_header(cells, line, default_locale, errors)
                if keys is None:
                    break
                continue
            if parsed.row_count >= MAX_ROWS:
                errors.add(line, None, "too_many_rows", f"More than {MAX_ROWS} rows")
                break
            parsed.row_count += 1
            row = _parse_row(
                cells, line, keys or [], default_locale, currency_exponent, errors, seen
            )
            if row is not None:
                parsed.rows.append(row)
            if errors.full:
                break
    except MalformedCsv as exc:
        errors.add(exc.line, None, "malformed_csv", str(exc))
    if not header_seen and not errors.items:
        errors.add(1, None, "empty_file", "The file is empty")
    elif header_seen and keys is not None and parsed.row_count == 0 and not errors.items:
        errors.add(1, None, "no_rows", "The file has a header but no rows")
    parsed.errors = errors.items
    return parsed


def _parse_row(
    cells: list[str],
    line: int,
    keys: list[str],
    default_locale: str,
    exponent: int,
    errors: ErrorList,
    seen: _Seen,
) -> ProductRow | None:
    before = errors.total
    if len(cells) > len(keys):
        errors.add(line, None, "column_count", f"{len(cells)} cells but {len(keys)} columns")
        return None
    values: dict[str, str] = {}
    bad: set[str] = set()
    for key, raw in zip(keys, cells + [""] * (len(keys) - len(cells)), strict=True):
        if "\x00" in raw:
            errors.add(
                line, key.split(":")[0], "invalid_text", "Cell contains an invalid character"
            )
            bad.add(key)
            continue
        values[key] = unescape_cell(raw.strip())
    sku = values.get("sku", "")
    if not sku and "sku" not in bad:
        errors.add(line, "sku", "required", "SKU is required")
    elif sku.lower() in seen.skus:
        errors.add(line, "sku", "duplicate_sku", f"SKU {sku[:40]} appears earlier in the file")
    if sku:
        seen.skus.add(sku.lower())
    names = {k[5:]: v for k, v in values.items() if k.startswith("name:") and v}
    if not values.get(f"name:{default_locale}") and f"name:{default_locale}" not in bad:
        errors.add(line, "name", "required", "Name is required")
    category = _category(values.get("category"), line, errors)
    barcodes = _barcodes(values.get("barcodes"), line, errors, seen)
    plu = _plu(values.get("plu"), line, errors, seen)
    price = None
    if values.get("price"):
        try:
            price = parse_amount(values["price"], exponent)
        except InvalidAmount:
            errors.add(line, "price", "invalid_price", f"Invalid price {values['price'][:40]!r}")
    unit_type = _enum(values.get("unit_type"), UNIT_TYPES, "unit_type", line, errors)
    status = _enum(values.get("status"), STATUSES, "status", line, errors)
    if errors.total > before:
        return None
    return ProductRow(
        line=line,
        sku=sku,
        names=names,
        category_path=category,
        brand=values.get("brand") or None,
        unit_type=unit_type,
        tax_class=values.get("tax_class") or None,
        barcodes=barcodes,
        plu=plu,
        price_minor=price,
        status=status,
    )


def _enum(value: str | None, allowed: frozenset[str], column: str, line: int, errors: ErrorList):
    if not value:
        return None
    lowered = value.lower()
    if lowered not in allowed:
        errors.add(line, column, "invalid_value", f"{column} must be one of {sorted(allowed)}")
        return None
    return lowered


def _category(value: str | None, line: int, errors: ErrorList) -> list[str] | None:
    if not value:
        return None
    segments = [s.strip() for s in value.split(">")]
    if not all(segments):
        errors.add(line, "category", "invalid_category", "Category path has an empty name")
        return None
    if len(segments) > MAX_CATEGORY_DEPTH:
        errors.add(
            line, "category", "category_too_deep", f"At most {MAX_CATEGORY_DEPTH} category levels"
        )
        return None
    return segments


def _plu(value: str | None, line: int, errors: ErrorList, seen: _Seen) -> str | None:
    if not value:
        return None
    try:
        plu = normalise_plu(value)
    except ValueError:
        errors.add(line, "plu", "invalid_plu", f"Invalid PLU {value[:40]!r} (1 to 6 digits)")
        return None
    if plu in seen.plus:
        errors.add(
            line,
            "plu",
            "duplicate_plu",
            f"PLU {plu} is also on line {seen.plus[plu]}",
        )
        return None
    seen.plus[plu] = line
    return plu


def _barcodes(value: str | None, line: int, errors: ErrorList, seen: _Seen) -> list[str] | None:
    if not value:
        return None
    codes: list[str] = []
    for raw in value.split("|"):
        if not raw.strip():
            continue
        try:
            code = normalise_barcode(raw)
        except InvalidBarcode as exc:
            errors.add(
                line,
                "barcodes",
                "invalid_barcode",
                f"Invalid barcode {raw.strip()[:40]!r} ({exc.reason})",
            )
            continue
        if code in codes:
            continue
        if code in seen.barcodes:
            errors.add(
                line,
                "barcodes",
                "duplicate_barcode",
                f"Barcode {raw.strip()[:40]} is on an earlier row",
            )
            continue
        codes.append(code)
    seen.barcodes.update(codes)
    return codes or None


# ---- export ----------------------------------------------------------------------------


def write_product_csv(
    rows: Iterable[ExportRow], *, locales: list[str], default_locale: str, currency_exponent: int
) -> str:
    extra = sorted({loc for loc in locales if loc != default_locale})
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(["sku", "name", *(f"name:{loc}" for loc in extra), *_FIXED_HEADERS])
    for r in rows:
        price = format_amount(r.price_minor, currency_exponent) if r.price_minor is not None else ""
        cells = [
            r.sku,
            r.names.get(default_locale, ""),
            *(r.names.get(loc, "") for loc in extra),
            " > ".join(r.category_path or []),
            r.brand or "",
            r.unit_type,
            r.tax_class,
            "|".join(display_barcode(c) for c in r.barcodes),
            r.plu or "",
            price,
            r.status,
        ]
        writer.writerow([escape_cell(c) for c in cells])
    return out.getvalue()
