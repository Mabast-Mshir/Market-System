from typing import Any, Literal

from pydantic.dataclasses import dataclass


@dataclass
class ReceiptLine:
    name: dict[str, Any]
    sku: str
    quantity: int
    unit_type: str
    unit_price_minor: int
    amount_minor: int
    discount_minor: int
    tax_rate_bp: int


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
    reference: str | None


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
