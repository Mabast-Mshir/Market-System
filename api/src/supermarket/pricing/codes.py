"""Shop-issued codes (markdown stickers, member cards, and later stored value) share one
namespace with product barcodes: a code is refused at registration if another kind holds it.

A code is compared exactly, upper-cased, and in its GTIN-equivalent forms (the 14-digit form
product barcodes are stored in, and the 13-, 12- and 8-digit forms the same number can be
printed in: stickers are stored as 13 digits, a member card as typed).
"""

from collections.abc import Iterable
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.catalogue.barcodes import InvalidBarcode, normalise_barcode
from supermarket.catalogue.models import Barcode
from supermarket.customers.models import Customer
from supermarket.pricing.markdown_models import MarkdownLabel

CodeKind = Literal["product", "markdown", "member_card", "stored_value"]
CHUNK = 5000
MASK = "•"


def mask_code(code: str) -> str:
    """A shop-issued code as audit rows, receipts, e-mails and lists show it (Global
    Constraints): four bullets, a space and the last 4 characters (`ABC12345` -> `•••• 2345`).
    The bullets are fixed, so the code's length is not revealed."""
    return f"{MASK * 4} {code[-4:]}"


def code_forms(code: str) -> set[str]:
    raw = code.strip()
    if not raw:
        return set()
    forms = {raw, raw.upper()}
    try:
        normalised = normalise_barcode(raw)
    except InvalidBarcode:
        return forms
    forms.add(normalised)
    if len(normalised) == 14 and normalised.isascii() and normalised.isdigit():
        for length in (13, 12, 8):
            head, tail = normalised[: 14 - length], normalised[14 - length :]
            if not head.strip("0"):  # only leading zeros dropped: the same GTIN
                forms.add(tail)
    return forms


def _eans(forms: Iterable[str]) -> list[str]:
    return [f for f in forms if len(f) == 13 and f.isascii() and f.isdigit()]


def _cards(forms: Iterable[str]) -> list[str]:
    return sorted({f.upper() for f in forms})


def code_in_use(session: Session, code: str) -> CodeKind | None:
    """The kind of code already holding `code`, or None."""
    forms = code_forms(code)
    if not forms:
        return None
    if session.scalar(select(Barcode.code).where(Barcode.code.in_(forms)).limit(1)):
        return "product"
    eans = _eans(forms)
    if eans and session.scalar(select(MarkdownLabel.id).where(MarkdownLabel.code.in_(eans))):
        return "markdown"
    if session.scalar(select(Customer.id).where(Customer.card_code.in_(_cards(forms))).limit(1)):
        return "member_card"
    return None


def shop_codes_in_use(session: Session, codes: Iterable[str]) -> dict[str, CodeKind]:
    """For a batch of codes (a catalogue import), the shop-issued kind holding each one that is
    taken. Product barcodes are not checked here (the caller knows their owners). One query per
    code table and chunk of codes, however many codes there are."""
    forms_of = {code: code_forms(code) for code in codes}
    found: dict[str, CodeKind] = {}
    all_forms = sorted({f for forms in forms_of.values() for f in forms})

    held_eans: set[str] = set()
    eans = _eans(all_forms)
    for i in range(0, len(eans), CHUNK):
        held_eans.update(
            session.scalars(
                select(MarkdownLabel.code).where(MarkdownLabel.code.in_(eans[i : i + CHUNK]))
            )
        )
    held_cards: set[str] = set()
    cards = _cards(all_forms)
    for i in range(0, len(cards), CHUNK):
        held_cards.update(
            c
            for c in session.scalars(
                select(Customer.card_code).where(Customer.card_code.in_(cards[i : i + CHUNK]))
            )
            if c is not None
        )
    for code, forms in forms_of.items():
        if held_eans.intersection(forms):
            found[code] = "markdown"
        elif held_cards.intersection(f.upper() for f in forms):
            found[code] = "member_card"
    return found
