import random
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from supermarket.checkout.rules import Rounding, line_amount
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.pricing.promotions import (
    PromoLine,
    PromoRule,
    allocate,
    price_basket,
    targets,
    validate_rule,
)

AT = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
HALF_UP = Rounding.HALF_UP

PROD_A = UUID(int=0xA)
PROD_B = UUID(int=0xB)
PROD_C = UUID(int=0xC)
CAT_FRUIT = UUID(int=0xF0)
CAT_FOOD = UUID(int=0xF1)


def rule(kind, *, n=1, **kw) -> PromoRule:
    base = dict(
        id=UUID(int=0x1000 + n),
        kind=kind,
        priority=0,
        stackable=False,
        members_only=False,
        starts_at=AT - timedelta(days=1),
        ends_at=AT + timedelta(days=1),
        x=None,
        y=None,
        percent_bp=None,
        amount_minor=None,
        price_minor=None,
        min_spend_minor=None,
        product_ids=frozenset(),
        category_ids=frozenset(),
        name={"en": f"promo {n}"},
    )
    base.update(kw)
    base["product_ids"] = frozenset(base["product_ids"])
    base["category_ids"] = frozenset(base["category_ids"])
    return PromoRule(**base)


def line(
    pos, product=PROD_A, *, qty=1, price=100, unit_type="each", eligible=True, cats=frozenset()
) -> PromoLine:
    amount = line_amount(unit_type=unit_type, quantity=qty, unit_price_minor=price, mode=HALF_UP)
    return PromoLine(
        line_id=UUID(int=0x5000 + pos),
        position=pos,
        product_id=product,
        category_ids=frozenset(cats),
        unit_type=unit_type,
        quantity=qty,
        unit_price_minor=price,
        amount_minor=amount,
        eligible=eligible,
    )


def price(lines, rules, *, at=AT, is_member=False, mode=HALF_UP):
    return price_basket(lines, rules, at=at, is_member=is_member, mode=mode)


def by_id(result):
    return {lp.line_id: lp for lp in result.lines}


# --- allocate -------------------------------------------------------------------------------


def test_allocate_sums_exactly():
    assert allocate(100, [1, 1, 1], HALF_UP) == [33, 34, 33]
    rng = random.Random(20261222)
    for _ in range(500):
        n = rng.randint(1, 12)
        weights = [rng.randint(0, 10_000) for _ in range(n)]
        total = rng.randint(0, 1_000_000)
        mode = rng.choice([Rounding.HALF_UP, Rounding.HALF_EVEN])
        shares = allocate(total, weights, mode)
        assert len(shares) == n
        assert sum(shares) == total
        assert all(s >= 0 for s in shares)


def test_allocate_edge_cases():
    assert allocate(50, [0, 0, 0], HALF_UP) == [50, 0, 0]
    assert allocate(0, [], HALF_UP) == []
    with pytest.raises(ValueError):
        allocate(5, [], HALF_UP)
    with pytest.raises(ValueError):
        allocate(-1, [1], HALF_UP)
    with pytest.raises(ValueError):
        allocate(10, [1, -1], HALF_UP)


def test_targets_by_product_or_ancestor_category():
    r = rule("percent_off", percent_bp=1000, category_ids=frozenset({CAT_FOOD}))
    assert targets(r, line(1, cats={CAT_FRUIT, CAT_FOOD}))
    assert not targets(r, line(1, cats={CAT_FRUIT}))
    assert targets(rule("percent_off", product_ids=frozenset({PROD_A})), line(1, PROD_A))
    assert not targets(rule("percent_off", product_ids=frozenset({PROD_A})), line(1, PROD_B))


# --- item kinds -----------------------------------------------------------------------------


def test_percent_off_line():
    lines = [line(1, qty=3, price=199)]
    res = price(lines, [rule("percent_off", percent_bp=1000, product_ids=frozenset({PROD_A}))])
    lp = res.lines[0]
    assert (lp.discount_minor, lp.net_minor) == (60, 537)
    assert res.discount_minor == 60
    assert len(res.applied) == 1 and res.applied[0].saving_minor == 60
    assert res.applied[0].line_ids == (lines[0].line_id,)


def test_percent_off_weight_line():
    lines = [line(1, qty=1255, price=1299, unit_type="weight")]
    res = price(lines, [rule("percent_off", percent_bp=1000, product_ids=frozenset({PROD_A}))])
    assert res.lines[0].discount_minor == 163  # 1630 * 10% = 163.0


def test_amount_off_capped_at_unit_price():
    res = price(
        [line(1, qty=2, price=50)],
        [rule("amount_off", amount_minor=100, product_ids=frozenset({PROD_A}))],
    )
    assert (res.lines[0].discount_minor, res.lines[0].net_minor) == (100, 0)


def test_amount_off_skips_weight_lines():
    res = price(
        [line(1, qty=500, price=1000, unit_type="weight")],
        [rule("amount_off", amount_minor=100, product_ids=frozenset({PROD_A}))],
    )
    assert res.discount_minor == 0 and res.applied == ()


def test_fixed_price_weight_line():
    res = price(
        [line(1, qty=1255, price=1299, unit_type="weight")],
        [rule("fixed_price", price_minor=999, product_ids=frozenset({PROD_A}))],
    )
    lp = res.lines[0]
    assert lp.net_minor == line_amount(
        unit_type="weight", quantity=1255, unit_price_minor=999, mode=HALF_UP
    )
    assert lp.net_minor == 1254
    assert lp.discount_minor == 376


def test_fixed_price_each_only_when_lower():
    r = rule("fixed_price", price_minor=150, product_ids=frozenset({PROD_A, PROD_B}))
    res = price([line(1, PROD_A, qty=2, price=199), line(2, PROD_B, qty=1, price=120)], [r])
    assert [lp.discount_minor for lp in res.lines] == [98, 0]
    assert res.applied[0].line_ids == (UUID(int=0x5001),)


def test_three_for_five():
    res = price(
        [line(1, qty=4, price=199)],
        [rule("x_for_price", x=3, price_minor=500, product_ids=frozenset({PROD_A}))],
    )
    lp = res.lines[0]
    assert lp.discount_minor == 97
    assert lp.net_minor == 500 + 199


def test_mix_and_match_uses_highest_priced_units_first():
    r = rule("x_for_price", x=3, price_minor=500, product_ids=frozenset({PROD_A, PROD_B}))
    res = price([line(1, PROD_B, qty=2, price=100), line(2, PROD_A, qty=2, price=250)], [r])
    lines = by_id(res)
    a, b = lines[UUID(int=0x5002)], lines[UUID(int=0x5001)]
    assert res.discount_minor == 100
    # Allocated by price over A, A, B (600): 250/600, 250/600, 100/600 of 100.
    assert allocate(100, [250, 250, 100], HALF_UP) == [42, 41, 17]
    assert a.discount_minor == 83 and b.discount_minor == 17
    assert b.net_minor == 100 + 83  # the remaining B is at full price


def test_bundle_not_cheaper_is_skipped():
    res = price(
        [line(1, qty=3, price=100)],
        [
            rule("x_for_price", n=1, priority=9, x=3, price_minor=400, product_ids={PROD_A}),
            rule("percent_off", n=2, percent_bp=1000, product_ids=frozenset({PROD_A})),
        ],
    )
    # The bundle gives nothing, so its units stay available for the 10%.
    assert res.discount_minor == 30
    assert [a.promotion_id for a in res.applied] == [UUID(int=0x1002)]


def test_buy_two_get_one_free_saves_the_cheapest_unit_shared_over_the_bundle():
    r = rule("buy_x_get_y", x=2, y=1, percent_bp=10000, product_ids=frozenset({PROD_A, PROD_B}))
    res = price([line(1, PROD_A, qty=2, price=300), line(2, PROD_B, qty=2, price=120)], [r])
    lines = by_id(res)
    # Sorted: 300, 300, 120 | 120 → one bundle saving the 120 unit; the last B is not in it.
    # Shared by price over the 720 bundle: 120 × 300/720 = 50, 50 and 120 × 120/720 = 20.
    assert res.discount_minor == 120
    assert lines[UUID(int=0x5001)].discount_minor == 100
    assert lines[UUID(int=0x5002)].discount_minor == 20


def test_buy_one_get_one_half_price():
    r = rule("buy_x_get_y", x=1, y=1, percent_bp=5000, product_ids=frozenset({PROD_A}))
    res = price([line(1, qty=5, price=199)], [r])
    # Two bundles of two; each cheaper unit half price: 2 × 99.5 → 2 × 100.
    assert res.lines[0].discount_minor == 200


def test_buy_one_get_one_free_on_two_lines_shares_the_saving():
    r = rule("buy_x_get_y", x=1, y=1, percent_bp=10000, product_ids=frozenset({PROD_A}))
    res = price([line(1, price=199), line(2, price=199)], [r])
    # 199 off 398: 99.5 → 100, then the rest. No line is free, so none refunds in full.
    assert [lp.discount_minor for lp in res.lines] == [100, 99]
    assert [lp.net_minor for lp in res.lines] == [99, 100]
    assert res.applied[0].line_ids == (UUID(int=0x5001), UUID(int=0x5002))


def test_buy_one_get_two_at_a_percentage_rounds_each_unit_then_shares():
    r = rule("buy_x_get_y", x=1, y=2, percent_bp=2500, product_ids={PROD_A, PROD_B, PROD_C})
    rows = [line(1, PROD_A, price=399), line(2, PROD_B, price=250), line(3, PROD_C, price=99)]
    res = price(rows, [r])
    # 25% of 250 = 62.5 → 63 and of 99 = 24.75 → 25: 88 saved, over 748 by price:
    # 88 × 399/748 = 46.9 → 47; 88 × 649/748 = 76.4 → 76, so 29; the rest 12.
    assert res.discount_minor == 88
    assert [lp.discount_minor for lp in res.lines] == [47, 29, 12]


def test_bundle_kinds_ignore_weight_lines():
    rules = [
        rule("x_for_price", n=1, x=2, price_minor=100, product_ids=frozenset({PROD_A})),
        rule("buy_x_get_y", n=2, x=1, y=1, percent_bp=10000, product_ids=frozenset({PROD_A})),
    ]
    res = price([line(1, qty=500, price=1000, unit_type="weight")], rules)
    assert res.discount_minor == 0


# --- ordering and stacking ------------------------------------------------------------------


def test_higher_priority_consumes_units_first():
    rules = [
        rule("percent_off", n=1, priority=5, percent_bp=1000, product_ids=frozenset({PROD_A})),
        rule("x_for_price", n=2, priority=10, x=3, price_minor=500, product_ids={PROD_A}),
    ]
    res = price([line(1, qty=4, price=199)], rules)
    lp = res.lines[0]
    assert [(a.promotion_id, a.discount_minor) for a in lp.applications] == [
        (UUID(int=0x1002), 97),
        (UUID(int=0x1001), 20),  # 10% of the 4th unit, 19.9 → 20
    ]
    assert [a.promotion_id for a in res.applied] == [UUID(int=0x1002), UUID(int=0x1001)]


def test_stackable_applies_on_discounted_price():
    rules = [
        rule("x_for_price", n=1, priority=1, x=3, price_minor=500, product_ids={PROD_A}),
        rule("percent_off", n=2, priority=99, stackable=True, percent_bp=500, product_ids={PROD_A}),
    ]
    res = price([line(1, qty=4, price=199)], rules)
    lp = res.lines[0]
    # Stackable runs after every non-stackable, whatever its priority: 5% of (500 + 199) = 34.95.
    assert [a.discount_minor for a in lp.applications] == [97, 35]
    assert lp.net_minor == 796 - 97 - 35


def test_only_first_qualifying_threshold_applies():
    rules = [
        rule("basket_threshold", n=1, priority=10, min_spend_minor=5000, amount_minor=500),
        rule("basket_threshold", n=2, priority=5, min_spend_minor=2000, amount_minor=200),
    ]
    big = price([line(1, qty=30, price=200)], rules)
    assert big.discount_minor == 500
    assert [a.promotion_id for a in big.applied] == [UUID(int=0x1001)]
    small = price([line(1, qty=15, price=200)], rules)
    assert small.discount_minor == 200
    assert [a.promotion_id for a in small.applied] == [UUID(int=0x1002)]


def test_threshold_percent_allocated_by_net():
    rules = [rule("basket_threshold", min_spend_minor=1000, percent_bp=1000)]
    res = price([line(1, PROD_A, qty=1, price=1000), line(2, PROD_B, qty=1, price=500)], rules)
    assert [lp.discount_minor for lp in res.lines] == [100, 50]
    assert res.applied[0].line_ids == (UUID(int=0x5001), UUID(int=0x5002))


def test_threshold_on_total_after_item_discounts():
    rules = [
        rule("amount_off", n=1, amount_minor=100, product_ids=frozenset({PROD_A})),
        rule("basket_threshold", n=2, min_spend_minor=2000, amount_minor=200),
    ]
    # 20.50 before discounts, 19.50 after: the threshold is not met.
    res = price([line(1, PROD_A, qty=1, price=1050), line(2, PROD_B, qty=1, price=1000)], rules)
    assert res.discount_minor == 100
    assert [a.promotion_id for a in res.applied] == [UUID(int=0x1001)]
    # 21.50 before, 20.50 after: met, and shared by the net amounts 950 and 1100.
    res = price([line(1, PROD_A, qty=1, price=1050), line(2, PROD_B, qty=1, price=1100)], rules)
    assert res.discount_minor == 300
    assert [lp.discount_minor for lp in res.lines] == [100 + 93, 107]


def test_threshold_amount_capped_at_subtotal():
    rules = [rule("basket_threshold", min_spend_minor=100, amount_minor=5000)]
    res = price([line(1, qty=1, price=300)], rules)
    assert (res.discount_minor, res.lines[0].net_minor) == (300, 0)


def test_members_only_ignored_without_member():
    rules = [
        rule("percent_off", members_only=True, percent_bp=1000, product_ids=frozenset({PROD_A}))
    ]
    assert price([line(1, qty=1, price=1000)], rules).discount_minor == 0
    assert price([line(1, qty=1, price=1000)], rules, is_member=True).discount_minor == 100


def test_label_override_markdown_lines_get_threshold_only():
    rules = [
        rule("percent_off", n=1, percent_bp=5000, product_ids=frozenset({PROD_A})),
        rule("percent_off", n=2, stackable=True, percent_bp=1000, product_ids={PROD_A}),
        rule("basket_threshold", n=3, min_spend_minor=1000, amount_minor=300),
    ]
    lines = [
        line(1, PROD_A, qty=1, price=1000, eligible=False),
        line(2, PROD_A, qty=1, price=1000),
    ]
    res = price(lines, rules)
    marked, normal = res.lines
    assert [a.promotion_id for a in marked.applications] == [UUID(int=0x1003)]
    assert [a.promotion_id for a in normal.applications] == [
        UUID(int=0x1001),
        UUID(int=0x1002),
        UUID(int=0x1003),
    ]
    # Normal: 1000 − 500 − 50 = 450. Subtotal 1450 ≥ 1000; 300 shared 1000 : 450.
    assert marked.discount_minor == 207
    assert normal.discount_minor == 550 + 93


def test_inactive_outside_period():
    r = rule("percent_off", percent_bp=1000, product_ids=frozenset({PROD_A}))
    lines = [line(1, qty=1, price=1000)]
    assert price(lines, [r], at=r.ends_at).discount_minor == 0
    assert price(lines, [r], at=r.starts_at - timedelta(microseconds=1)).discount_minor == 0
    assert price(lines, [r], at=r.starts_at).discount_minor == 100


def test_ties_break_by_id():
    rules = [
        rule("percent_off", n=7, priority=3, percent_bp=2000, product_ids=frozenset({PROD_A})),
        rule("percent_off", n=4, priority=3, percent_bp=1000, product_ids=frozenset({PROD_A})),
    ]
    res = price([line(1, qty=1, price=1000)], rules)
    assert [a.promotion_id for a in res.applied] == [UUID(int=0x1004)]
    assert res.discount_minor == 100


def test_line_discount_never_exceeds_amount():
    rules = [
        rule("fixed_price", n=1, price_minor=1, product_ids=frozenset({PROD_A})),
        rule("percent_off", n=2, stackable=True, percent_bp=10000, product_ids={PROD_A}),
        rule("basket_threshold", n=3, min_spend_minor=1, amount_minor=100),
    ]
    res = price([line(1, qty=3, price=199)], rules)
    lp = res.lines[0]
    assert lp.net_minor == 0 and lp.discount_minor == 597
    assert all(a.discount_minor >= 0 for a in lp.applications)
    # The basket is already 0, so the threshold (min 0.01) is not met and saves nothing.
    assert [a.promotion_id for a in res.applied] == [UUID(int=0x1001), UUID(int=0x1002)]


def test_inputs_not_mutated_and_rounding_mode_passed():
    lines = [line(1, qty=1, price=5)]
    rules = [rule("percent_off", percent_bp=5000, product_ids=frozenset({PROD_A}))]
    before = (list(lines), list(rules))
    assert price(lines, rules, mode=Rounding.HALF_UP).discount_minor == 3  # 2.5 → 3
    assert price(lines, rules, mode=Rounding.HALF_EVEN).discount_minor == 2  # 2.5 → 2
    assert (lines, rules) == before


def test_same_input_same_result():
    rules = [
        rule("x_for_price", n=1, priority=10, x=3, price_minor=500, product_ids={PROD_A, PROD_B}),
        rule("buy_x_get_y", n=2, priority=10, x=1, y=1, percent_bp=5000, product_ids={PROD_C}),
        rule("percent_off", n=3, priority=5, percent_bp=1000, category_ids={CAT_FOOD}),
        rule("percent_off", n=4, stackable=True, percent_bp=300, category_ids={CAT_FOOD}),
        rule("fixed_price", n=5, priority=1, price_minor=899, product_ids={PROD_C}),
        rule("basket_threshold", n=6, priority=2, min_spend_minor=1000, amount_minor=150),
        rule("basket_threshold", n=7, priority=8, min_spend_minor=1000, percent_bp=500),
    ]
    lines = [
        line(1, PROD_A, qty=2, price=250, cats={CAT_FOOD}),
        line(2, PROD_B, qty=3, price=199, cats={CAT_FOOD}),
        line(3, PROD_C, qty=3, price=999, cats={CAT_FOOD}),
        line(4, PROD_A, qty=1, price=250, cats={CAT_FOOD}),
        line(5, PROD_B, qty=1, price=199, eligible=False, cats={CAT_FOOD}),
        line(6, PROD_A, qty=742, price=1299, unit_type="weight", cats={CAT_FRUIT, CAT_FOOD}),
    ]
    reference = price(lines, rules)
    assert reference.discount_minor > 0
    assert [lp.line_id for lp in reference.lines] == [ln.line_id for ln in lines]
    assert sum(lp.discount_minor for lp in reference.lines) == reference.discount_minor
    assert sum(a.saving_minor for a in reference.applied) == reference.discount_minor
    rng = random.Random(7)
    for _ in range(50):
        shuffled_lines = rng.sample(lines, len(lines))
        shuffled_rules = rng.sample(rules, len(rules))
        result = price(shuffled_lines, shuffled_rules)
        assert [lp.line_id for lp in result.lines] == [ln.line_id for ln in shuffled_lines]
        assert by_id(result) == by_id(reference)
        assert result.applied == reference.applied
        assert result.discount_minor == reference.discount_minor


# --- validation -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        (dict(kind="percent_off", percent_bp=0, product_ids={PROD_A}), "percent_invalid"),
        (dict(kind="percent_off", percent_bp=10001, product_ids={PROD_A}), "percent_invalid"),
        (dict(kind="x_for_price", x=1, price_minor=500, product_ids={PROD_A}), "x_invalid"),
        (
            dict(kind="buy_x_get_y", x=0, y=1, percent_bp=10000, product_ids={PROD_A}),
            "x_invalid",
        ),
        (
            dict(kind="buy_x_get_y", x=1, y=0, percent_bp=10000, product_ids={PROD_A}),
            "x_invalid",
        ),
        (dict(kind="percent_off", product_ids={PROD_A}), "value_missing"),
        (dict(kind="amount_off", product_ids={PROD_A}), "value_missing"),
        (dict(kind="fixed_price", product_ids={PROD_A}), "value_missing"),
        (dict(kind="x_for_price", x=3, product_ids={PROD_A}), "value_missing"),
        (dict(kind="buy_x_get_y", x=1, y=1, product_ids={PROD_A}), "value_missing"),
        (dict(kind="basket_threshold", min_spend_minor=1000), "value_missing"),
        (dict(kind="basket_threshold", amount_minor=100), "value_missing"),
        (dict(kind="percent_off", percent_bp=1000), "targets_required"),
        (
            dict(kind="basket_threshold", min_spend_minor=1, amount_minor=1, product_ids={PROD_A}),
            "targets_forbidden",
        ),
        (
            dict(kind="basket_threshold", min_spend_minor=1, amount_minor=1, category_ids={PROD_A}),
            "targets_forbidden",
        ),
        (
            dict(kind="amount_off", stackable=True, amount_minor=100, product_ids={PROD_A}),
            "stackable_kind",
        ),
        (
            dict(
                kind="percent_off",
                percent_bp=1000,
                product_ids={PROD_A},
                ends_at=AT - timedelta(days=1),
            ),
            "period_invalid",
        ),
        (dict(kind="amount_off", amount_minor=0, product_ids={PROD_A}), "amount_invalid"),
        (
            dict(kind="fixed_price", price_minor=MAX_AMOUNT_MINOR + 1, product_ids={PROD_A}),
            "amount_invalid",
        ),
        (dict(kind="basket_threshold", min_spend_minor=0, amount_minor=100), "amount_invalid"),
    ],
)
def test_validate_rule_codes(kwargs, code):
    with pytest.raises(ValueError) as e:
        validate_rule(rule(**kwargs))
    assert str(e.value) == code


def test_validate_rule_accepts_valid_rules():
    for r in [
        rule("percent_off", percent_bp=10000, stackable=True, category_ids=frozenset({CAT_FOOD})),
        rule("amount_off", amount_minor=MAX_AMOUNT_MINOR, product_ids=frozenset({PROD_A})),
        rule("fixed_price", price_minor=1, product_ids=frozenset({PROD_A})),
        rule("x_for_price", x=2, price_minor=300, product_ids=frozenset({PROD_A})),
        rule("buy_x_get_y", x=1, y=1, percent_bp=1, product_ids=frozenset({PROD_A})),
        rule("basket_threshold", min_spend_minor=1, percent_bp=500),
        replace(rule("basket_threshold", min_spend_minor=2000, amount_minor=200), priority=7),
    ]:
        validate_rule(r)


def test_promotions_module_imports_no_framework_modules():
    code = (
        "import sys, supermarket.pricing.promotions\n"
        "banned = ('sqlalchemy', 'fastapi', 'psycopg', 'pydantic')\n"
        "bad = [m for m in sys.modules if m.split('.')[0] in banned]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
