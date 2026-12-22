"""The card guard for free text (§2): no reason, note or reference may carry a card number."""

from supermarket.checkout import rules
from supermarket.core.errors import ValidationFailed


def refuse_card_text(text: str | None) -> None:
    """422 card_number if the text holds a card-number-like digit run (the run-based detector)."""
    if text and rules.contains_card_number(text):
        raise ValidationFailed("Do not enter a card number here", code="card_number")
