"""Pure rule of a stock count: how far the stock is from what was counted.

The shop trades while it is counted. Goods arrive in the stockroom, and go back to the supplier
from there; customers, and whoever throws something away, take goods from the shelf. So:

* The stock is compared as it was at the latest shelf entry. What left the shelf before it is
  missing from both sides, what leaves later from neither.
* What the stockroom received, or sent back, between the two latest entries is in only one of the
  two counts: it is added to what is expected if the stockroom was counted last, else taken off.
* The correction of a delivery that had come before the stockroom was counted moves no goods. If
  it was made between counting the stockroom and the shelf, the shelf entry's balance has it
  already, so it is left out of what was received in between (`corrected`).

With one area only, the latest entry's balance is what is expected.
"""

from collections.abc import Sequence
from typing import Literal, NamedTuple

Area = Literal["shelf", "stockroom"]


class CountEntry(NamedTuple):
    area: Area
    quantity: int
    balance: int  # the stock when it was counted
    # Deliveries, their corrections and supplier returns, as one sum from a fixed moment on.
    received: int
    # Of a shelf entry: how much of that was corrected since the latest stockroom entry on
    # documents that were posted before it.
    corrected: int = 0


def expected(entries: Sequence[CountEntry]) -> int:
    """What the system says there should have been. `entries` in the order they were counted."""
    if not entries:
        raise ValueError("no entries")
    latest = {entry.area: (place, entry) for place, entry in enumerate(entries)}
    if len(latest) == 1:
        return entries[-1].balance
    (shelf_at, shelf), (stockroom_at, stockroom) = latest["shelf"], latest["stockroom"]
    between = stockroom.received - shelf.received
    if stockroom_at < shelf_at:
        between += shelf.corrected
    return shelf.balance + between


def correction(entries: Sequence[CountEntry]) -> int:
    """The live entries of a product: what was counted, less what is expected."""
    return sum(entry.quantity for entry in entries) - expected(entries)
