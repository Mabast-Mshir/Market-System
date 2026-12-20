import unicodedata

_SEPARATORS = frozenset(".,\u066b")
_MAX_DIGITS = 18
# Money crosses JSON as numbers, which browsers hold exactly only up to 2**53 - 1.
MAX_AMOUNT_MINOR = 2**53 - 1  # 9007199254740991; also fits a PostgreSQL bigint


class InvalidAmount(ValueError):
    pass


def parse_amount(text: str, exponent: int) -> int:
    """Parse a user-typed amount into integer minor units.

    Accepts Unicode decimal digits (category Nd) and exactly one decimal
    separator ('.', ',' or U+066B) with at least one digit on each side of it,
    at most 18 digits in all. Everything else is rejected.
    """
    s = text.strip()
    whole: list[str] = []
    frac: list[str] = []
    target = whole
    seen_sep = False
    for ch in s:
        if ch in _SEPARATORS:
            if seen_sep:
                raise InvalidAmount(f"invalid amount: {text!r}")
            seen_sep = True
            target = frac
        elif unicodedata.category(ch) == "Nd":
            target.append(str(unicodedata.decimal(ch)))
        else:
            raise InvalidAmount(f"invalid amount: {text!r}")
    if not whole or (seen_sep and not frac):
        raise InvalidAmount(f"invalid amount: {text!r}")
    if len(whole) + len(frac) > _MAX_DIGITS:
        raise InvalidAmount(f"too many digits: {text[:40]!r}")
    kept, extra = frac[:exponent], frac[exponent:]
    if any(d != "0" for d in extra):
        raise InvalidAmount(f"too many decimal places: {text!r}")
    digits = "".join(whole) + "".join(kept) + "0" * (exponent - len(kept))
    value = int(digits)
    if value > MAX_AMOUNT_MINOR:
        raise InvalidAmount(f"amount too large: {text[:40]!r}")
    return value


def format_amount(minor: int, exponent: int) -> str:
    sign = "-" if minor < 0 else ""
    digits = str(abs(minor))
    if exponent == 0:
        return sign + digits
    digits = digits.rjust(exponent + 1, "0")
    return f"{sign}{digits[:-exponent]}.{digits[-exponent:]}"
