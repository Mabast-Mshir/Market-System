"""Barcode rules: GTIN normalisation and display forms. Pure; no framework imports."""

import re

GTIN_LENGTHS = frozenset({8, 12, 13, 14})
_INTERNAL = re.compile(r"[A-Za-z0-9-]{1,32}")


class InvalidBarcode(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(f"Invalid barcode: {reason}")
        self.reason = reason


def _is_ascii_digits(value: str) -> bool:
    return value.isascii() and value.isdigit()


def gtin_check_digit(body: str) -> int:
    """GS1 mod-10 check digit for a GTIN body (the code without its check digit)."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10


def normalise_barcode(raw: str) -> str:
    """GTIN-8/12/13/14 become a zero-padded GTIN-14; other codes are uppercased internal codes."""
    code = raw.strip()
    if _is_ascii_digits(code) and len(code) in GTIN_LENGTHS:
        if gtin_check_digit(code[:-1]) != int(code[-1]):
            raise InvalidBarcode("check_digit")
        return code.zfill(14)
    if _INTERNAL.fullmatch(code):
        return code.upper()
    raise InvalidBarcode("format")


def display_barcode(code: str) -> str:
    """The shortest familiar form of a normalised code (EAN-8, EAN-13 or the full GTIN-14)."""
    if len(code) == 14 and _is_ascii_digits(code):
        if code.startswith("000000"):
            return code[6:]
        if code.startswith("0"):
            return code[1:]
    return code
