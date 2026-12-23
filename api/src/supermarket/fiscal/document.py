from datetime import datetime
from typing import Any, Literal

from pydantic import Field
from pydantic.dataclasses import dataclass


@dataclass
class LinePromotion:
    """A promotion's discount on one line, its name in the receipt's locale."""

    name: str
    discount_minor: int


@dataclass
class ReceiptPromotion:
    """A promotion's whole saving on the receipt."""

    name: str
    saving_minor: int


@dataclass
class ReceiptLoyalty:
    """The member's points on a sale receipt: earned and spent by the sale, and the balance
    right after it."""

    points_earned: int
    points_redeemed: int
    balance: int


@dataclass
class ReceiptCardLoad:
    """A gift card the sale activated or reloaded: its masked code, the amount put on it and
    the card's balance right after."""

    code_masked: str
    amount_minor: int
    balance_after: int


@dataclass
class ReceiptStoreCredit:
    """The credit note a refund to store credit issued, printed on the return receipt with
    its code as a Code 128 barcode. `code` is in full only on the receipt a till prints
    (and its approved reprints); anywhere else it is masked."""

    code: str
    amount_minor: int
    expires_at: datetime | None


@dataclass
class ReceiptLine:
    name: dict[str, Any]
    sku: str
    quantity: int
    unit_type: str
    unit_price_minor: int
    amount_minor: int  # what was paid for the line, after promotions
    discount_minor: int
    tax_rate_bp: int
    # printed under the line: the promotion's name and -discount
    promotions: list[LinePromotion] = Field(default_factory=list)


@dataclass
class TaxBand:
    rate_bp: int
    amount_minor: int
    tax_minor: int


@dataclass
class ReceiptPayment:
    method: str
    label: str
    amount_minor: int
    reference: str | None  # a gift card: its masked code
    # a gift card: the card's balance right after this sale or refund (None otherwise)
    balance_after: int | None = None


@dataclass
class ReceiptDoc:
    kind: Literal["sale", "return", "no_sale"]
    header: dict[str, Any]
    receipt_code: str
    till_code: str
    cashier: str
    local_time: str
    lines: list[ReceiptLine]
    amount_minor: int
    tax_minor: int
    total_minor: int
    bands: list[TaxBand]
    payments: list[ReceiptPayment]
    cash_tendered_minor: int
    change_minor: int
    cash_rounding_minor: int
    currency_code: str
    currency_exponent: int
    locale: str
    is_copy: bool
    is_manual: bool
    barcode: str
    # The cash actually paid (a sale) or paid out (a return) after cash rounding: the receipt
    # prints Total, then Cash rounding, then this.
    cash_due_minor: int = 0
    # The promotions applied, in the order they were applied; under the total the receipt
    # prints "You saved" with savings_minor (their sum).
    promotions: list[ReceiptPromotion] = Field(default_factory=list)
    savings_minor: int = 0
    # A member's sale: the points it earned and spent and the balance after (None otherwise).
    loyalty: ReceiptLoyalty | None = None
    # Gift card loads, printed after the lines: they are not goods (no tax, no lines).
    card_loads: list[ReceiptCardLoad] = Field(default_factory=list)
    # A refund to store credit: the credit note it issued (None otherwise).
    store_credit: ReceiptStoreCredit | None = None
