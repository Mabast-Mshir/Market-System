import pytest

from supermarket.auth.permissions import Permission
from supermarket.stock.rules import ADJUSTMENT_PERMISSIONS, MAX_DELTA, MovementType, validate_delta


@pytest.mark.parametrize(
    "t,delta,ok",
    [
        (MovementType.RECEIVED, 5, True),
        (MovementType.RECEIVED, -5, False),
        (MovementType.RECEIVED, 0, False),
        (MovementType.SOLD, -1, True),
        (MovementType.SOLD, 1, False),
        (MovementType.CUSTOMER_RETURN, 2, True),
        (MovementType.CUSTOMER_RETURN, -2, False),
        (MovementType.SUPPLIER_RETURN, -2, True),
        (MovementType.SUPPLIER_RETURN, 2, False),
        (MovementType.DAMAGED, -1, True),
        (MovementType.DAMAGED, 1, False),
        (MovementType.EXPIRED, -1, True),
        (MovementType.EXPIRED, 1, False),
        (MovementType.UNKNOWN_LOSS, -1, True),
        (MovementType.UNKNOWN_LOSS, 1, False),
        (MovementType.COUNT_CORRECTION, -3, True),
        (MovementType.COUNT_CORRECTION, 3, True),
        (MovementType.COUNT_CORRECTION, 0, False),
        (MovementType.TRANSFER_IN, 4, True),
        (MovementType.TRANSFER_IN, -4, False),
        (MovementType.TRANSFER_OUT, -4, True),
        (MovementType.TRANSFER_OUT, 4, False),
        (MovementType.OPENING_BALANCE, 9, True),
        (MovementType.OPENING_BALANCE, -9, False),
        (MovementType.RECEIPT_CORRECTION, 3, True),
        (MovementType.RECEIPT_CORRECTION, -3, True),
        (MovementType.RECEIPT_CORRECTION, 0, False),
        (MovementType.RECEIVED, MAX_DELTA, True),
        (MovementType.RECEIVED, MAX_DELTA + 1, False),
        (MovementType.COUNT_CORRECTION, -MAX_DELTA, True),
        (MovementType.COUNT_CORRECTION, -MAX_DELTA - 1, False),
    ],
)
def test_validate_delta(t, delta, ok):
    if ok:
        validate_delta(t, delta)
    else:
        with pytest.raises(ValueError):
            validate_delta(t, delta)


def test_every_type_has_a_sign_rule():
    for t in MovementType:
        assert any(_accepts(t, d) for d in (1, -1)), t


def _accepts(t, d):
    try:
        validate_delta(t, d)
    except ValueError:
        return False
    return True


def test_adjustment_permissions():
    assert ADJUSTMENT_PERMISSIONS == {
        MovementType.DAMAGED: Permission.STOCK_RECORD_WASTE,
        MovementType.EXPIRED: Permission.STOCK_RECORD_WASTE,
        MovementType.UNKNOWN_LOSS: Permission.STOCK_ADJUST,
        MovementType.COUNT_CORRECTION: Permission.STOCK_ADJUST,
        MovementType.OPENING_BALANCE: Permission.STOCK_ADJUST,
    }
