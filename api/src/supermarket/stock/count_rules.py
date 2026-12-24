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

After the count, goods go on moving, and that is left as it is. But a movement that only mends the
records moves no goods, and may well mend the very difference that was counted: until the count
is posted, such movements are added to what is expected (`records_changed`).
"""

from collections.abc import Iterable, Sequence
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
    place: int = 0  # in the ledger of the product, among its movements and the other entries


class Mend(NamedTuple):
    """A movement that mends the records: of a document (a delivery's correction, or the void of
    a supplier return), or a stock or opening balance typed by hand."""

    quantity: int
    place: int
    document_place: int | None = None  # where the document itself is; None: by hand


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


def goods_seen[Place](entries: Sequence[tuple[str, Place]]) -> Place:
    """Goods of documents posted before this place were counted. `entries` are the areas and
    places in order: the latest stockroom entry decides, or with one area only, the latest."""
    latest = dict(entries)
    return latest["stockroom"] if len(latest) == 2 else entries[-1][1]


def records_changed(entries: Sequence[CountEntry], mends: Iterable[Mend]) -> int:
    """What is to be added to `expected`, given the mends made so far.

    One by hand counts from the entry whose balance is the reference: the latest shelf entry, if
    both areas were counted. One of a document counts from the last entry (those before it are in
    `received`), if the goods had been there when the stockroom was counted, or, with one area
    only, when that was. The goods of a later document are new, whatever is typed about them."""
    latest = {entry.area: entry.place for entry in entries}
    last = entries[-1].place
    reference = latest["shelf"] if len(latest) == 2 else last
    seen = goods_seen([(entry.area, entry.place) for entry in entries])
    return sum(
        mend.quantity
        for mend in mends
        if (
            mend.place > reference
            if mend.document_place is None
            else mend.place > last and mend.document_place < seen
        )
    )


def correction(entries: Sequence[CountEntry], mends: Iterable[Mend] = ()) -> int:
    """The live entries of a product: what was counted, less what is expected."""
    counted = sum(entry.quantity for entry in entries)
    return counted - expected(entries) - records_changed(entries, mends)
