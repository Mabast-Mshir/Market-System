"""Pure stock rules: movement types, sign rules and who may adjust by hand."""

from enum import StrEnum

from supermarket.auth.permissions import Permission

# Quantities are integers in the product's base unit (pieces, or grams for weighed goods).
# The bound keeps both the bigint column and the running balance far from overflow.
MAX_DELTA = 10**12


class MovementType(StrEnum):
    RECEIVED = "received"
    SOLD = "sold"
    CUSTOMER_RETURN = "customer_return"
    SUPPLIER_RETURN = "supplier_return"
    DAMAGED = "damaged"
    EXPIRED = "expired"
    UNKNOWN_LOSS = "unknown_loss"
    COUNT_CORRECTION = "count_correction"
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"
    OPENING_BALANCE = "opening_balance"
    RECEIPT_CORRECTION = "receipt_correction"  # of a posted delivery or supplier return


_POSITIVE, _NEGATIVE, _ANY = 1, -1, 0

_SIGNS: dict[MovementType, int] = {
    MovementType.RECEIVED: _POSITIVE,
    MovementType.SOLD: _NEGATIVE,
    MovementType.CUSTOMER_RETURN: _POSITIVE,
    MovementType.SUPPLIER_RETURN: _NEGATIVE,
    MovementType.DAMAGED: _NEGATIVE,
    MovementType.EXPIRED: _NEGATIVE,
    MovementType.UNKNOWN_LOSS: _NEGATIVE,
    MovementType.COUNT_CORRECTION: _ANY,
    MovementType.TRANSFER_IN: _POSITIVE,
    MovementType.TRANSFER_OUT: _NEGATIVE,
    MovementType.OPENING_BALANCE: _POSITIVE,
    MovementType.RECEIPT_CORRECTION: _ANY,
}

ADJUSTMENT_PERMISSIONS: dict[MovementType, Permission] = {
    MovementType.DAMAGED: Permission.STOCK_RECORD_WASTE,
    MovementType.EXPIRED: Permission.STOCK_RECORD_WASTE,
    MovementType.UNKNOWN_LOSS: Permission.STOCK_ADJUST,
    MovementType.COUNT_CORRECTION: Permission.STOCK_ADJUST,
    MovementType.OPENING_BALANCE: Permission.STOCK_ADJUST,
}


def validate_delta(movement_type: MovementType, delta: int) -> None:
    """Raise ValueError unless delta is non-zero, within bounds and has the type's sign."""
    if delta == 0:
        raise ValueError("quantity change cannot be zero")
    if abs(delta) > MAX_DELTA:
        raise ValueError(f"quantity change cannot exceed {MAX_DELTA} in size")
    sign = _SIGNS[movement_type]
    if sign == _POSITIVE and delta < 0:
        raise ValueError(f"{movement_type.value} must increase stock")
    if sign == _NEGATIVE and delta > 0:
        raise ValueError(f"{movement_type.value} must decrease stock")
