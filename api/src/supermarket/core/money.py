import unicodedata

_SEPARATORS = frozenset(".,\u066b")


class InvalidAmount(ValueError):
    pass


def parse_amount(text: str, exponent: int) -> int:
    """Parse a user-typed amount into integer minor units.

    Accepts Unicode decimal digits (category Nd) and exactly one decimal
    separator ('.', ',' or U+066B). Everything else is rejected.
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
    if not whole and not frac:
        raise InvalidAmount(f"invalid amount: {text!r}")
    kept, extra = frac[:exponent], frac[exponent:]
    if any(d != "0" for d in extra):
        raise InvalidAmount(f"too many decimal places: {text!r}")
    digits = "".join(whole) + "".join(kept) + "0" * (exponent - len(kept))
    return int(digits)


def format_amount(minor: int, exponent: int) -> str:
    sign = "-" if minor < 0 else ""
    digits = str(abs(minor))
    if exponent == 0:
        return sign + digits
    digits = digits.rjust(exponent + 1, "0")
    return f"{sign}{digits[:-exponent]}.{digits[-exponent:]}"
