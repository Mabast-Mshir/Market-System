"""Pure promotions engine: which promotions apply to a basket, and how much each line saves.

Standard library and checkout rules only. No floats anywhere in money maths.

Order (spec §7.6): active rules sorted by priority descending, then id ascending.
Non-stackable item promotions run first; each unit of a line is consumed by at most one of
them. Stackable promotions (only `percent_off`) run next on the already-discounted amount.
Last, the first basket threshold in that order whose minimum spend the basket meets.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from supermarket.checkout.rules import Rounding, divide_round, line_amount
from supermarket.core.money import MAX_AMOUNT_MINOR

Kind = Literal[
    "percent_off", "amount_off", "fixed_price", "x_for_price", "buy_x_get_y", "basket_threshold"
]

_BUNDLE_KINDS = frozenset({"x_for_price", "buy_x_get_y"})
_EACH_ONLY_KINDS = frozenset({"amount_off", "x_for_price", "buy_x_get_y"})
_FULL_BP = 10_000


@dataclass(frozen=True)
class PromoRule:
    id: UUID
    kind: Kind
    priority: int
    stackable: bool
    members_only: bool
    starts_at: datetime
    ends_at: datetime
    x: int | None
    y: int | None
    percent_bp: int | None
    amount_minor: int | None
    price_minor: int | None
    min_spend_minor: int | None
    product_ids: frozenset[UUID]
    category_ids: frozenset[UUID]
    name: Mapping[str, str]


@dataclass(frozen=True)
class PromoLine:
    line_id: UUID
    position: int
    product_id: UUID
    category_ids: frozenset[UUID]  # the product's category and all its ancestors
    unit_type: Literal["each", "weight"]
    quantity: int
    unit_price_minor: int
    amount_minor: int
    eligible: bool  # price_source == "price"


@dataclass(frozen=True)
class Application:
    promotion_id: UUID
    discount_minor: int


@dataclass(frozen=True)
class LinePricing:
    line_id: UUID
    discount_minor: int
    net_minor: int
    applications: tuple[Application, ...]


@dataclass(frozen=True)
class Applied:
    promotion_id: UUID
    kind: Kind
    name: Mapping[str, str]
    saving_minor: int
    line_ids: tuple[UUID, ...]


@dataclass(frozen=True)
class PricingResult:
    lines: tuple[LinePricing, ...]  # input order
    applied: tuple[Applied, ...]  # application order
    discount_minor: int


def allocate(total: int, weights: Sequence[int], mode: Rounding) -> list[int]:
    """Split `total` by `weights` with cumulative rounding; the shares sum exactly to `total`.
    If every weight is 0 the whole total goes to the first item."""
    if total < 0 or any(w < 0 for w in weights):
        raise ValueError("allocate needs a non-negative total and weights")
    if not weights:
        if total:
            raise ValueError("allocate needs weights for a non-zero total")
        return []
    weight_sum = sum(weights)
    if weight_sum == 0:
        return [total] + [0] * (len(weights) - 1)
    shares: list[int] = []
    cumulative = 0
    allocated = 0
    for weight in weights:
        cumulative += weight
        upto = divide_round(total * cumulative, weight_sum, mode)
        shares.append(upto - allocated)
        allocated = upto
    return shares


def targets(rule: PromoRule, line: PromoLine) -> bool:
    return line.product_id in rule.product_ids or not rule.category_ids.isdisjoint(
        line.category_ids
    )


def applies_to_unit(kind: Kind, unit_type: Literal["each", "weight"]) -> bool:
    """Whether a promotion of this kind can discount a product sold that way at all."""
    return unit_type == "each" or kind not in _EACH_ONLY_KINDS


def _value_present(rule: PromoRule) -> bool:
    match rule.kind:
        case "percent_off" | "buy_x_get_y":
            return rule.percent_bp is not None
        case "amount_off":
            return rule.amount_minor is not None
        case "fixed_price" | "x_for_price":
            return rule.price_minor is not None
        case "basket_threshold":
            return rule.min_spend_minor is not None and (
                rule.amount_minor is not None or rule.percent_bp is not None
            )
    raise ValueError(f"unknown promotion kind: {rule.kind!r}")


def validate_rule(rule: PromoRule) -> None:
    """Raise ValueError(code) for the first problem found."""
    if rule.ends_at <= rule.starts_at:
        raise ValueError("period_invalid")
    if rule.stackable and rule.kind != "percent_off":
        raise ValueError("stackable_kind")
    has_targets = bool(rule.product_ids or rule.category_ids)
    if rule.kind == "basket_threshold":
        if has_targets:
            raise ValueError("targets_forbidden")
    elif not has_targets:
        raise ValueError("targets_required")
    if rule.kind == "x_for_price" and (rule.x is None or rule.x < 2):
        raise ValueError("x_invalid")
    if rule.kind == "buy_x_get_y" and (
        rule.x is None or rule.x < 1 or rule.y is None or rule.y < 1
    ):
        raise ValueError("x_invalid")
    if not _value_present(rule):
        raise ValueError("value_missing")
    if rule.percent_bp is not None and not 1 <= rule.percent_bp <= _FULL_BP:
        raise ValueError("percent_invalid")
    for amount in (rule.amount_minor, rule.price_minor, rule.min_spend_minor):
        if amount is not None and not 1 <= amount <= MAX_AMOUNT_MINOR:
            raise ValueError("amount_invalid")


class _LineState:
    __slots__ = ("line", "available", "discount", "applications")

    def __init__(self, line: PromoLine):
        self.line = line
        self.available = line.quantity if line.unit_type == "each" else 1
        self.discount = 0
        self.applications: list[Application] = []

    @property
    def net(self) -> int:
        return self.line.amount_minor - self.discount

    def apply(self, promotion_id: UUID, discount: int) -> int:
        """Record a discount, capped so the line never goes below 0; returns what was taken."""
        discount = min(discount, self.net)
        if discount > 0:
            self.discount += discount
            self.applications.append(Application(promotion_id, discount))
        return max(discount, 0)


def _item_discounts(
    rule: PromoRule, states: Sequence[_LineState], mode: Rounding
) -> dict[int, tuple[int, int]]:
    """Per-state-index (discount, units consumed) for a non-stackable item promotion."""
    out: dict[int, tuple[int, int]] = {}
    candidates = [
        (i, s)
        for i, s in enumerate(states)
        if s.available > 0
        and s.line.eligible
        and targets(rule, s.line)
        and applies_to_unit(rule.kind, s.line.unit_type)
    ]
    if rule.kind in _BUNDLE_KINDS:
        return _bundle_discounts(rule, candidates, mode)
    for i, s in candidates:
        ln = s.line
        k = s.available
        match rule.kind:
            case "percent_off":
                assert rule.percent_bp is not None
                base = k * ln.unit_price_minor if ln.unit_type == "each" else ln.amount_minor
                discount = divide_round(base * rule.percent_bp, _FULL_BP, mode)
            case "amount_off":
                assert rule.amount_minor is not None
                discount = k * min(rule.amount_minor, ln.unit_price_minor)
            case "fixed_price":
                assert rule.price_minor is not None
                if rule.price_minor >= ln.unit_price_minor:
                    continue
                if ln.unit_type == "each":
                    discount = k * (ln.unit_price_minor - rule.price_minor)
                else:
                    discount = ln.amount_minor - line_amount(
                        unit_type="weight",
                        quantity=ln.quantity,
                        unit_price_minor=rule.price_minor,
                        mode=mode,
                    )
            case _:
                raise ValueError(f"unknown promotion kind: {rule.kind!r}")
        if discount > 0:
            out[i] = (discount, k)
    return out


def _bundle_discounts(
    rule: PromoRule, candidates: Sequence[tuple[int, _LineState]], mode: Rounding
) -> dict[int, tuple[int, int]]:
    # One entry per available unit: (state index, unit price), highest price first.
    units = [
        (i, s.line.unit_price_minor)
        for i, s in sorted(
            candidates,
            key=lambda c: (-c[1].line.unit_price_minor, c[1].line.position, c[1].line.line_id),
        )
        for _ in range(s.available)
    ]
    assert rule.x is not None
    size = rule.x if rule.kind == "x_for_price" else rule.x + (rule.y or 0)
    out: dict[int, tuple[int, int]] = {}
    for start in range(0, len(units) - size + 1, size):
        bundle = units[start : start + size]
        prices = [p for _, p in bundle]
        if rule.kind == "x_for_price":
            assert rule.price_minor is not None
            saving = sum(prices) - rule.price_minor
        else:
            assert rule.percent_bp is not None
            # the cheapest `y` units of the bundle, each rounded on its own
            saving = sum(
                divide_round(p * rule.percent_bp, _FULL_BP, mode) for p in prices[rule.x :]
            )
        if saving <= 0:
            break  # later bundles are no dearer, so none of them saves either
        # Shared by every unit of the bundle: with the whole saving on the free unit, returning
        # a paid one would refund everything and leave the customer the free one.
        shares = allocate(saving, prices, mode)
        for (i, _), share in zip(bundle, shares, strict=True):
            discount, used = out.get(i, (0, 0))
            out[i] = (discount + share, used + 1)
    return out


def _is_active(rule: PromoRule, at: datetime, is_member: bool) -> bool:
    return rule.starts_at <= at < rule.ends_at and (is_member or not rule.members_only)


def price_basket(
    lines: Sequence[PromoLine],
    rules: Sequence[PromoRule],
    *,
    at: datetime,
    is_member: bool,
    mode: Rounding,
) -> PricingResult:
    states = [_LineState(ln) for ln in lines]
    active = sorted(
        (r for r in rules if _is_active(r, at, is_member)), key=lambda r: (-r.priority, r.id)
    )
    item = [r for r in active if r.kind != "basket_threshold" and not r.stackable]
    stackable = [r for r in active if r.kind != "basket_threshold" and r.stackable]
    thresholds = [r for r in active if r.kind == "basket_threshold"]
    applied: list[Applied] = []

    def record(rule: PromoRule, takes: dict[int, int]) -> None:
        saving = 0
        touched: list[PromoLine] = []
        for i, discount in takes.items():
            taken = states[i].apply(rule.id, discount)
            if taken > 0:
                saving += taken
                touched.append(states[i].line)
        if saving > 0:
            touched.sort(key=lambda ln: (ln.position, ln.line_id))
            applied.append(
                Applied(rule.id, rule.kind, rule.name, saving, tuple(t.line_id for t in touched))
            )

    for rule in item:
        found = _item_discounts(rule, states, mode)
        for i, (_, used) in found.items():
            states[i].available -= used
        record(rule, {i: d for i, (d, _) in found.items()})

    for rule in stackable:
        assert rule.percent_bp is not None
        record(
            rule,
            {
                i: divide_round(s.net * rule.percent_bp, _FULL_BP, mode)
                for i, s in enumerate(states)
                if s.line.eligible and targets(rule, s.line)
            },
        )

    # Allocation must not depend on input order, so lines are weighted in position order.
    ordered = sorted(range(len(states)), key=lambda i: (lines[i].position, lines[i].line_id))
    subtotal = sum(s.net for s in states)
    for rule in thresholds:
        assert rule.min_spend_minor is not None
        if subtotal < rule.min_spend_minor:
            continue
        if rule.amount_minor is not None:
            total = min(rule.amount_minor, subtotal)
        else:
            assert rule.percent_bp is not None
            total = divide_round(subtotal * rule.percent_bp, _FULL_BP, mode)
        shares = allocate(total, [states[i].net for i in ordered], mode)
        record(rule, dict(zip(ordered, shares, strict=True)))
        break

    result_lines = tuple(
        LinePricing(s.line.line_id, s.discount, s.net, tuple(s.applications)) for s in states
    )
    return PricingResult(
        lines=result_lines,
        applied=tuple(applied),
        discount_minor=sum(s.discount for s in states),
    )
