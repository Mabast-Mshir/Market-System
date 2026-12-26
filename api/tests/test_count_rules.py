"""What a stock count corrects, worked out by hand and then against a simulated shop."""

import random

import pytest

from supermarket.stock.count_rules import (
    CountEntry,
    Mend,
    Since,
    as_of,
    corrected_between,
    correction,
    expected,
)

SHELF, STOCKROOM = "shelf", "stockroom"


def shelf(quantity, balance, received=0, corrected=0):
    return CountEntry(SHELF, quantity, balance, received, corrected)


def stockroom(quantity, balance, received=0):
    return CountEntry(STOCKROOM, quantity, balance, received, 0)


# The system says 20. Really there are 18: 6 on the shelf and 12 in the stockroom, so 2 are lost
# and the correction is -2, whatever moves between counting the two.
@pytest.mark.parametrize(
    ("between", "entries"),
    [
        ("nothing, shelf first", [shelf(6, 20), stockroom(12, 20)]),
        ("nothing, stockroom first", [stockroom(12, 20), shelf(6, 20)]),
        # 1 sold: gone from the shelf after it was counted, or before
        ("a sale, shelf first", [shelf(6, 20), stockroom(12, 19)]),
        ("a sale, stockroom first", [stockroom(12, 20), shelf(5, 19)]),
        # 10 delivered into the stockroom, before it was counted, or after
        ("a delivery, shelf first", [shelf(6, 20), stockroom(22, 30, 10)]),
        ("a delivery, stockroom first", [stockroom(12, 20), shelf(6, 30, 10)]),
        # 3 sent back from the stockroom
        ("a supplier return, shelf first", [shelf(6, 20), stockroom(9, 17, -3)]),
        ("a supplier return, stockroom first", [stockroom(12, 20), shelf(6, 17, -3)]),
        # 1 thrown away by hand: from the shelf
        ("waste, shelf first", [shelf(6, 20), stockroom(12, 19)]),
        ("waste, stockroom first", [stockroom(12, 20), shelf(5, 19)]),
        # A delivery of 10 typed as 100 came between the two, and was corrected before the second
        ("a corrected delivery, shelf first", [shelf(6, 20), stockroom(22, 30, 10)]),
        ("a corrected delivery, stockroom first", [stockroom(12, 20), shelf(6, 30, 10)]),
    ],
)
def test_correction_rule_cases(between, entries):
    assert correction(entries) == -2, between


# A delivery that came before the count was typed as 100 instead of 10: the system says 110 where
# it should say 20. Between counting the two it is corrected. No goods move: the count finds the
# same 6 and 12, and the loss is still 2.
def test_a_correction_of_an_earlier_delivery_moves_no_goods():
    assert correction([shelf(6, 110), stockroom(12, 20, -90)]) == -2
    assert correction([stockroom(12, 110), shelf(6, 20, -90, corrected=-90)]) == -2


def test_one_area_or_several_entries():
    assert correction([shelf(7, 10)]) == -3
    assert correction([stockroom(12, 10)]) == 2
    assert expected([stockroom(12, 10, 5)]) == 10  # deliveries are in its own balance
    # two shelves: 4 and 3 are 7; one sold after the first was counted
    assert correction([shelf(4, 8), shelf(3, 7)]) == 0
    # the latest entry of each area counts; 5 were delivered after the first stockroom entry
    assert correction([shelf(4, 20), stockroom(9, 20), shelf(2, 19), stockroom(10, 24, 5)]) == 1
    assert correction([shelf(0, 0)]) == 0
    assert correction([shelf(0, -4)]) == 4  # sold below zero, and there is none


def test_nothing_counted_is_refused():
    with pytest.raises(ValueError, match="no entries"):
        correction([])


# 10 came and were typed as 100; 10 are counted. What is mended afterwards is not corrected twice.
def test_records_mended_after_the_count():
    def one(place):
        return CountEntry(SHELF, 10, 100, 0, place=place)

    assert correction([one(5)], [Mend(-90, 6, document_place=1)]) == 0
    assert correction([one(5)], [Mend(-90, 6)]) == 0  # by hand
    assert correction([one(5)], [Mend(-90, 4)]) == -90  # before it: the balance has it
    assert correction([one(5)], [Mend(-90, 8, document_place=7)]) == -90  # of new goods


def test_records_mended_when_both_areas_are_counted():
    """6 and 12 are there, the system says 20 at place 3 and 7; 2 are missing."""
    first, second = CountEntry(SHELF, 6, 20, 0, place=3), CountEntry(STOCKROOM, 12, 20, 0, place=7)
    for mend, expected_correction in (
        (Mend(-2, 5), 0),  # by hand between the two: after the balance of the shelf
        (Mend(-2, 8), 0),
        (Mend(-2, 8, document_place=1), 0),
        (Mend(-2, 8, document_place=5), 0),  # counted in the stockroom
        (Mend(-2, 9, document_place=8), -2),
    ):
        assert correction([first, second], [mend]) == expected_correction, mend
    first, second = CountEntry(STOCKROOM, 12, 20, 0, place=3), CountEntry(SHELF, 6, 20, 0, place=7)
    for mend, expected_correction in (
        (Mend(-2, 5), -2),  # the balance of the shelf has it
        (Mend(-2, 8), 0),
        (Mend(-2, 8, document_place=1), 0),
        (Mend(-2, 8, document_place=5), -2),  # came after the stockroom was counted
    ):
        assert correction([first, second], [mend]) == expected_correction, mend


@pytest.mark.parametrize("seed", range(300))
def test_the_stock_is_right_whenever_the_records_are_mended(seed):
    """A shop where every movement is recorded, some wrongly and mended at any moment up to
    posting. The correction leaves the system wrong by just what is still to be mended on
    documents that came after the count."""
    rng = random.Random(seed)
    on_shelf, in_store = rng.randint(200, 300), rng.randint(200, 300)
    system = on_shelf + in_store + rng.randint(-5, 5)
    received = place = 0
    wrong: list[tuple[int, int]] = []  # documents: by how much they are over, and their place
    mends: list[Mend] = []
    entries: list[CountEntry] = []

    def happen(kind=None):
        nonlocal on_shelf, in_store, system, received, place
        place += 1
        kind = kind or rng.choice(["sale", "delivery", "fix", "fix", "return", "by hand"])
        n = rng.randint(1, 9)
        if kind == "sale":
            on_shelf, system = on_shelf - n, system - n
        elif kind in ("delivery", "return"):
            n, over = (n if kind == "delivery" else -n), rng.choice([0, 20, -7])
            in_store += n
            system, received = system + n + over, received + n + over
            if over:
                wrong.append((over, place))
        elif kind == "by hand":
            system += n - 5
            mends.append(Mend(n - 5, place))
        elif wrong:
            over, came = wrong.pop(rng.randrange(len(wrong)))
            system, received = system - over, received - over
            mends.append(Mend(-over, place, came))

    for area in rng.choice([[SHELF, STOCKROOM], [STOCKROOM, SHELF]]):
        for _ in range(rng.randint(0, 6)):
            happen()
        place += 1
        quantity = on_shelf if area == SHELF else in_store
        corrected = 0
        if area == SHELF and entries:
            seen = entries[-1].place
            corrected = sum(
                m.quantity
                for m in mends
                if m.document_place is not None and m.document_place < seen < m.place
            )
        entries.append(CountEntry(area, quantity, system, received, corrected, place))
        stockroom_at = next((e.place for e in entries if e.area == STOCKROOM), 0)
    for _ in range(rng.randint(0, 8)):
        happen()
    # A document that came after the stockroom was counted is still wrong until it is mended.
    system += correction(entries, mends)
    assert system == on_shelf + in_store + sum(over for over, came in wrong if came > stockroom_at)


# 10 are counted at place 5. By the time that arrives, 2 were sold, 6 delivered, an earlier
# delivery lost 3 on paper, and a loss was typed in.
def test_an_entry_that_arrives_late_is_judged_as_it_was_counted():
    since = [
        Since(-2, 6),
        Since(6, 7, arrival=True),
        Since(-3, 8, arrival=True),
        Since(-1, 9),
        Since(-7, 4),  # before it was counted: the figures of today have it, and so has the entry
    ]
    assert as_of(100, 40, since, 5) == (100, 37)
    assert as_of(100, 40, since, 8) == (101, 40)
    assert as_of(100, 40, [], 5) == (100, 40)


def test_what_another_count_corrected_meanwhile_stays_corrected():
    """The system said 100 and there are 90. That is counted, and before it arrives another count
    finds the same and corrects it: there is nothing left to correct."""
    balance, received = as_of(88, 0, [Since(-10, 6, by_count=True), Since(-2, 7)], 5)
    assert (balance, received) == (90, 0)
    assert correction([CountEntry(SHELF, 90, balance, received, place=5)]) == 0


def test_entries_count_in_the_order_of_their_places():
    first = CountEntry(STOCKROOM, 12, 110, 0, place=3)
    last = CountEntry(SHELF, 6, 20, -90, corrected=-90, place=7)
    assert correction([first, last]) == correction([last, first]) == -2
    mend = Mend(-2, 8, document_place=5)
    assert correction([last, first], [mend]) == correction([first, last], [mend])
    # two of one area: the later one's stock is what is expected
    early, late = CountEntry(SHELF, 4, 20, 0, place=2), CountEntry(SHELF, 3, 7, 0, place=4)
    assert correction([late, early]) == 0


@pytest.mark.parametrize("seed", range(400))
def test_entries_that_arrive_late_and_out_of_order(seed):
    """The shop of the test above, but every entry may wait on its phone while the shop goes on,
    also several of one area, and the last to be counted may be the first to arrive. What each
    of them stores is what it would have stored at once, and the stock ends right."""
    rng = random.Random(seed)
    on_shelf, in_store = rng.randint(200, 300), rng.randint(200, 300)
    system = on_shelf + in_store + rng.randint(-5, 5)
    received = place = 0
    wrong: list[tuple[int, int]] = []
    mends: list[Mend] = []
    moves: list[Since] = []

    def move(n, arrival=False):
        nonlocal system, received
        system, received = system + n, received + (n if arrival else 0)
        moves.append(Since(n, place, arrival))

    def happen():
        nonlocal on_shelf, in_store, place
        place += 1
        n = rng.randint(1, 9)
        kind = rng.choice(
            ["sale", "waste", "till return", "delivery", "sent back", "fix", "fix", "hand"]
        )
        if kind in ("sale", "waste"):
            on_shelf -= n
            move(-n)
        elif kind == "till return":
            on_shelf += n
            move(n)
        elif kind in ("delivery", "sent back"):
            n, over = (n if kind == "delivery" else -n), rng.choice([0, 20, -7])
            in_store += n
            move(n + over, arrival=True)
            if over:
                wrong.append((over, place))
        elif kind == "hand":
            move(n - 5)
            mends.append(Mend(n - 5, place))
        elif wrong:
            over, came = wrong.pop(rng.randrange(len(wrong)))
            move(-over, arrival=True)
            mends.append(Mend(-over, place, came))

    waiting: list[tuple[str, int, int, tuple[int, int]]] = []
    entries: list[CountEntry] = []

    def arrive():
        area, quantity, at, then = waiting.pop(rng.randrange(len(waiting)))
        assert as_of(system, received, moves, at) == then
        entries.append(CountEntry(area, quantity, *then, place=at))

    # A part of an area is counted at once with the rest of it, so that the parts add up.
    for area in rng.choice([[SHELF, STOCKROOM], [STOCKROOM, SHELF]]):
        for _ in range(rng.randint(0, 5)):
            happen()
        whole = on_shelf if area == SHELF else in_store
        part = rng.randint(0, whole)
        for quantity in (part, whole - part) if rng.random() < 0.5 else (whole,):
            place += 1
            waiting.append((area, quantity, place, (system, received)))
        while waiting and rng.random() < 0.4:
            arrive()
    for _ in range(rng.randint(0, 8)):
        happen()
        if waiting and rng.random() < 0.3:
            arrive()
    while waiting:
        arrive()
    stockroom_at = max(e.place for e in entries if e.area == STOCKROOM)
    entries = [
        e._replace(corrected=corrected_between(mends, before[-1], e.place))
        if e.area == SHELF
        and (
            before := sorted(b.place for b in entries if b.area == STOCKROOM and b.place < e.place)
        )
        else e
        for e in entries
    ]
    system += correction(entries, mends)
    assert system == on_shelf + in_store + sum(over for over, came in wrong if came > stockroom_at)
