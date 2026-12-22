"""Shop-issued codes (markdown stickers, and later member cards and stored value) share one
namespace with product barcodes: a code is refused at registration if another kind holds it.

A code is compared exactly and in its GTIN-normalised forms (the 14-digit form product
barcodes are stored in, and the 13-digit EAN form stickers are stored in).
"""

from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.catalogue.barcodes import InvalidBarcode, normalise_barcode
from supermarket.catalogue.models import Barcode
from supermarket.pricing.markdown_models import MarkdownLabel

CodeKind = Literal["product", "markdown", "member_card", "stored_value"]


def code_forms(code: str) -> set[str]:
    raw = code.strip()
    forms = {raw} if raw else set()
    try:
        normalised = normalise_barcode(raw)
    except InvalidBarcode:
        return forms
    forms.add(normalised)
    if len(normalised) == 14 and normalised.isdigit() and normalised.startswith("0"):
        forms.add(normalised[1:])
    return forms


def code_in_use(session: Session, code: str) -> CodeKind | None:
    """The kind of code already holding `code`, or None."""
    forms = code_forms(code)
    if not forms:
        return None
    if session.scalar(select(Barcode.code).where(Barcode.code.in_(forms)).limit(1)):
        return "product"
    eans = [f for f in forms if len(f) == 13]
    if eans and session.scalar(select(MarkdownLabel.id).where(MarkdownLabel.code.in_(eans))):
        return "markdown"
    return None
