"""Scale (in-store weighed/priced) EAN-13 labels and PLU codes. Pure; stdlib and barcodes only.

A layout describes one label format as a 13-character pattern: a 2-digit literal prefix 20-29,
then ``I`` item code digits, ``V`` value digits, ``X`` ignored digits and a final ``C`` EAN check
digit.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from supermarket.catalogue.barcodes import InvalidBarcode, gtin_check_digit

ValueKind = Literal["weight_g", "price_minor"]
_VALUE_KINDS = ("weight_g", "price_minor")
_PATTERN = re.compile(r"2[0-9]([IVX]*)C")
_PLU = re.compile(r"[0-9]{1,6}")


@dataclass(frozen=True)
class ScaleLayout:
    pattern: str
    value_kind: ValueKind
    value_scale: int = 1


@dataclass(frozen=True)
class ScaleRead:
    item_code: str
    value_kind: str
    value: int


def _validate(layout: ScaleLayout) -> None:
    pattern = layout.pattern
    if (
        not isinstance(pattern, str)
        or len(pattern) != 13
        or not pattern.isascii()
        or not _PATTERN.fullmatch(pattern)
        or layout.value_kind not in _VALUE_KINDS
        or isinstance(layout.value_scale, bool)
        or not isinstance(layout.value_scale, int)
        or layout.value_scale < 1
    ):
        raise ValueError("layout_invalid")
    body = pattern[2:-1]
    for letter, low, high in (("I", 1, 6), ("V", 4, 6)):
        runs = re.findall(f"{letter}+", body)
        if len(runs) != 1 or not low <= len(runs[0]) <= high:
            raise ValueError("layout_invalid")


def parse_layouts(raw: list[dict]) -> list[ScaleLayout]:
    layouts: list[ScaleLayout] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("layout_invalid")
        try:
            layout = ScaleLayout(
                pattern=item["pattern"],
                value_kind=item["value_kind"],
                value_scale=item.get("value_scale", 1),
            )
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("layout_invalid") from exc
        _validate(layout)
        layouts.append(layout)
    prefixes = [layout.pattern[:2] for layout in layouts]
    if len(set(prefixes)) != len(prefixes):
        raise ValueError("layout_overlap")
    return layouts


def normalise_plu(text: str) -> str:
    """1-6 ASCII digits with leading zeros stripped ("0" when all zeros)."""
    if not (text.isascii() and _PLU.fullmatch(text)):
        raise ValueError("plu_invalid")
    return text.lstrip("0") or "0"


def read_scale_barcode(scanned: str, layouts: Sequence[ScaleLayout]) -> ScaleRead | None:
    """Decode a scale label, or None if no layout's prefix matches the scan."""
    code = scanned.strip()
    if not (code.isascii() and code.isdigit()):
        return None
    if len(code) == 14 and code[0] == "0":
        code = code[1:]
    if len(code) != 13:
        return None
    layout = next((lay for lay in layouts if code.startswith(lay.pattern[:2])), None)
    if layout is None:
        return None
    if gtin_check_digit(code[:-1]) != int(code[-1]):
        raise InvalidBarcode("check_digit")
    item = "".join(d for d, p in zip(code, layout.pattern, strict=True) if p == "I")
    value = "".join(d for d, p in zip(code, layout.pattern, strict=True) if p == "V")
    return ScaleRead(item.lstrip("0") or "0", layout.value_kind, int(value) * layout.value_scale)
