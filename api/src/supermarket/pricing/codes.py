"""Shop-issued codes (markdown stickers, member cards, gift cards and store credit notes) and
suppliers' case barcodes share one namespace with product barcodes: a code is refused at
registration if another kind holds it.

A code is compared exactly, upper-cased, and in its GTIN-equivalent forms (the 14-digit form
product barcodes are stored in, and the 13-, 12- and 8-digit forms the same number can be
printed in: stickers are stored as 13 digits, member cards and stored-value codes upper-cased).
"""

from collections.abc import Iterable
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.catalogue.barcodes import InvalidBarcode, normalise_barcode
from supermarket.catalogue.models import Barcode
from supermarket.customers.models import Customer
from supermarket.pricing.markdown_models import MarkdownLabel
from supermarket.stored_value.models import StoredValueAccount
from supermarket.suppliers.models import SupplierProduct

CodeKind = Literal["product", "case", "markdown", "member_card", "stored_value"]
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
    if session.scalar(
        select(SupplierProduct.product_id).where(SupplierProduct.case_barcode.in_(forms)).limit(1)
    ):
        return "case"
    eans = _eans(forms)
    if eans and session.scalar(select(MarkdownLabel.id).where(MarkdownLabel.code.in_(eans))):
        return "markdown"
    cards = _cards(forms)
    if session.scalar(select(Customer.id).where(Customer.card_code.in_(cards)).limit(1)):
        return "member_card"
    if session.scalar(
        select(StoredValueAccount.id).where(StoredValueAccount.code.in_(cards)).limit(1)
    ):
        return "stored_value"
    return None


def _held(session: Session, column, values: list[str]) -> set[str]:  # noqa: ANN001
    held: set[str] = set()
    for i in range(0, len(values), CHUNK):
        held.update(
            v for v in session.scalars(select(column).where(column.in_(values[i : i + CHUNK]))) if v
        )
    return held


def shop_codes_in_use(
    session: Session, codes: Iterable[str], *, products: bool = False
) -> dict[str, CodeKind]:
    """For a batch of codes (a catalogue import, a gift card batch), the kind holding each one
    that is taken. Product barcodes are checked only with `products` (an import knows their
    owners). One query per code table and chunk of codes, however many codes there are."""
    forms_of = {code: code_forms(code) for code in codes}
    found: dict[str, CodeKind] = {}
    all_forms = sorted({f for forms in forms_of.values() for f in forms})

    held_products = _held(session, Barcode.code, all_forms) if products else set()
    held_case = _held(session, SupplierProduct.case_barcode, all_forms)
    held_eans = _held(session, MarkdownLabel.code, _eans(all_forms))
    cards = _cards(all_forms)
    held_cards = _held(session, Customer.card_code, cards)
    held_stored = _held(session, StoredValueAccount.code, cards)
    for code, forms in forms_of.items():
        upper = {f.upper() for f in forms}
        if held_products.intersection(forms):
            found[code] = "product"
        elif held_case.intersection(forms):
            found[code] = "case"
        elif held_eans.intersection(forms):
            found[code] = "markdown"
        elif held_cards.intersection(upper):
            found[code] = "member_card"
        elif held_stored.intersection(upper):
            found[code] = "stored_value"
    return found
