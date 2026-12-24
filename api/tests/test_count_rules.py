"""What a stock count corrects, worked out by hand and then against a simulated shop."""

import random

import pytest

from supermarket.stock.count_rules import CountEntry, correction, expected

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


@pytest.mark.parametrize("seed", range(300))
def test_the_correction_is_the_true_difference_in_any_order(seed):
    """A shop where every movement is recorded, some deliveries wrongly and corrected later.
    Whatever happens before, between and after the two entries, the correction makes the system
    say what is there, once every delivery that came before the last entry is corrected."""
    rng = random.Random(seed)
    lost = rng.randint(-5, 5)
    on_shelf, in_store = rng.randint(200, 300), rng.randint(200, 300)
    system = on_shelf + in_store + lost
    received = 0
    wrong: list[tuple[int, int]] = []  # (by how much a delivery is over, when it came)
    since_stockroom = 0
    stockroom_at = None
    entries = []

    def happen(step, sales_only=False):
        nonlocal on_shelf, in_store, system, received, since_stockroom
        kind = "sale" if sales_only else rng.choice(["sale", "delivery", "fix", "return"])
        n = rng.randint(1, 9)
        if kind == "sale":
            on_shelf, system = on_shelf - n, system - n
        elif kind == "delivery":
            over = rng.choice([0, 20, -n])
            in_store += n
            system, received = system + n + over, received + n + over
            if over:
                wrong.append((over, step))
        elif kind == "return":
            in_store, system, received = in_store - n, system - n, received - n
        elif wrong:
            over, came = wrong.pop(rng.randrange(len(wrong)))
            system, received = system - over, received - over
            if stockroom_at is not None and came < stockroom_at:
                since_stockroom -= over

    areas = rng.sample([SHELF, STOCKROOM], 2)
    step = 0
    for area in areas:
        for _ in range(rng.randint(0, 6)):
            step += 1
            happen(step)
        if area == areas[-1]:
            while wrong:
                over, came = wrong.pop()
                system, received = system - over, received - over
                if stockroom_at is not None and came < stockroom_at:
                    since_stockroom -= over
        step += 1
        if area == SHELF:
            entries.append(CountEntry(SHELF, on_shelf, system, received, since_stockroom))
        else:
            entries.append(CountEntry(STOCKROOM, in_store, system, received, 0))
            stockroom_at = step
    for _ in range(3):
        happen(step, sales_only=True)
    assert system + correction(entries) == on_shelf + in_store
