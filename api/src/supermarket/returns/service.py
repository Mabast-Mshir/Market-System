"""Returns: refunds against a sale (with a receipt) or at today's price (without one).

Lock order (ruling L1, applied to returns): `authorize` first (own session, before any lock),
then the actor's own shift row, then a per-sale advisory lock (sale lines are insert-only, so
there is no FOR UPDATE), then this till's `till_counters` row, then the keys of the products
returned in sorted id order (as in a sale), then stock inside `record_movement` in sorted
product order. The refund is planned twice: an unlocked preview
decides which approvals to ask for, and the plan under the lock is what gets written. The
counter is locked and incremented only after every check has passed, so a refused return never
consumes a receipt number; the write phase runs in a savepoint, so a failure part-way leaves
nothing behind. The member's `loyalty_accounts` row is locked after the counter (lock order
step 6): a return of a member's sale reverses its share of the points the sale earned, and a
refund to `points` gives back its share of the points the sale spent. A refund to
`gift_card` goes back to a card the sale was paid with; that card's `stored_value_accounts`
row is locked after the points account (step 7). A refund to `store_credit` issues a new
credit note: a new account, so nothing to wait for, inserted after those locks. It is allowed
by the store's `store_credit_refunds` setting, and for a sale that was paid with store credit
whatever the setting says, then up to what was paid that way (uncapped when the setting is
`always`). Gift card loads are never returned: a return's lines are sale lines (goods) only.

For a sale paid with a gift card, store credit or points (its "credit tenders"), the refunds in
cash and to recorded methods (bank card) share one limit: the part not paid with credit tenders
(`refund_limits`); more needs `refunds.credit_as_cash`. The cap on each non-cash method applies
as well, and no approval lifts it. Both are checked in the preview, before asking for an
approval, and again under the per-sale lock. Amounts are compared before cash rounding.

Quantities are grams for weight products and pieces for each products, like stock balances.
Stores whose prices exclude tax refund the line tax on top of the amount, mirroring the sale
total; otherwise a line's refund is its (discounted) amount.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue.models import Product
from supermarket.catalogue.service import lock_product_keys
from supermarket.checkout import basket_service, rules
from supermarket.checkout.approval import ApprovalIn, authorize
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.sale_models import Sale, SaleLine, SalePayment
from supermarket.checkout.sale_service import clean_tender_reference, get_sale
from supermarket.checkout.settings_models import CheckoutSettings
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.checkout.tills_models import Till, TillCounter
from supermarket.core.context import Ctx
from supermarket.core.errors import (
    Conflict,
    DomainError,
    NotFound,
    PermissionDenied,
    ValidationFailed,
)
from supermarket.core.idempotency import hash_request
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.customers import loyalty
from supermarket.customers.loyalty_rules import points_share
from supermarket.customers.models import Customer, LoyaltyAccount
from supermarket.pricing.tax_service import current_rate_bp
from supermarket.returns.models import Return, ReturnLine
from supermarket.shifts.service import add_drawer_entry, require_own_shift
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement
from supermarket.stored_value import service as stored_value
from supermarket.stored_value.models import StoredValueAccount
from supermarket.stored_value.service import mask_code
from supermarket.stores.models import Store

KEY_CONSTRAINT = "returns_idempotency_key_key"
REASON_MAX = 200
MAX_LINES = 100
WASTE_REASON = "customer return: waste"
# Tenders that hold value in the shop. Each kind has one tender, whose code is the kind (the
# settings enforce it), so a sale payment's method tells them even if the tender was removed.
CREDIT_TENDERS = frozenset({"gift_card", "store_credit", "points"})


class ReturnLineBody(BaseModel):
    sale_line_id: UUID | None = None
    product_id: UUID | None = None
    quantity: StrictInt
    disposition: Literal["sellable", "waste"]


class ReturnBody(BaseModel):
    idempotency_key: UUID
    sale_id: UUID | None = None
    lines: list[ReturnLineBody] = Field(min_length=1, max_length=MAX_LINES)
    method: str
    reference: str | None = None
    code: str | None = None  # a refund to a gift card: the card's code
    reason: str | None = None
    approval: ApprovalIn | None = None


@dataclass
class _Setup:
    """Everything about the request that does not depend on locked rows."""

    store: Store
    cfg: CheckoutSettings
    sale: Sale | None
    is_cash: bool
    is_points: bool
    reference: str | None
    reason: str | None
    card_id: UUID | None = None  # a refund to a gift card: the card the sale used
    is_store_credit: bool = False  # a refund to a new store credit note


@dataclass
class _Planned:
    sale_line_id: UUID | None
    product_id: UUID
    quantity: int
    unit_price_minor: int
    refund_minor: int
    tax_rate_bp: int
    tax_minor: int
    disposition: str


@dataclass
class _Plan:
    lines: list[_Planned]
    refund_minor: int
    tax_minor: int


def _by_key(ctx: Ctx, key: UUID) -> Return | None:
    return ctx.session.execute(
        select(Return)
        .where(Return.idempotency_key == key)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _request_hash(body: ReturnBody) -> str | None:
    """What the cashier decided. Not the approval: the same refund is sent without one, with one
    refused and with a new one. Of a card's code only the part that receipts show: the hash must
    not be a way to find the rest."""
    code = (body.code or "").strip().upper()
    return hash_request(
        {
            "sale_id": str(body.sale_id) if body.sale_id else None,
            "lines": [ln.model_dump(mode="json") for ln in body.lines],
            "method": body.method,
            "reference": (body.reference or "").strip(),
            "code": mask_code(code) if code else "",
            "reason": (body.reason or "").strip(),
        }
    )


def _replay_or_conflict(ctx: Ctx, ret: Return, request_hash: str | None) -> tuple[Return, bool]:
    if ret.store_id == ctx.store_id and ret.request_hash in (None, request_hash):
        return ret, False
    raise Conflict("This idempotency key was used for another return", code="idempotency_conflict")


def _setup(ctx: Ctx, body: ReturnBody) -> _Setup:
    """Validate the body against the store's settings (and the sale, when there is one)."""
    assert ctx.store_id is not None
    session = ctx.session
    store = session.get(Store, ctx.store_id)
    if store is None:
        raise NotFound("Store not found")
    cfg = get_checkout_settings(session, ctx.store_id)
    if not body.lines:
        raise ValidationFailed("A return needs at least one line", code="lines_required")
    reason = body.reason.strip() if body.reason is not None else None
    sale: Sale | None = None
    if body.sale_id is not None:
        sale = get_sale(ctx, body.sale_id)  # store-scoped: another store's sale is a 404
        seen: set[UUID] = set()
        for ln in body.lines:
            if ln.sale_line_id is None:
                raise ValidationFailed("Every line needs a sale line", code="sale_line_required")
            if ln.sale_line_id in seen:
                raise ValidationFailed(
                    "A sale line can be named only once per return",
                    code="duplicate_line",
                    details={"sale_line_id": str(ln.sale_line_id)},
                )
            seen.add(ln.sale_line_id)
        if reason is not None and len(reason) > REASON_MAX:
            raise ValidationFailed("The reason is too long", code="reason_invalid")
        reason = reason or None
    else:
        if not reason or len(reason) > REASON_MAX:
            raise ValidationFailed(
                "A reason of 1-200 characters is required", code="reason_required"
            )
        for ln in body.lines:
            if ln.product_id is None:
                raise ValidationFailed("Every line needs a product", code="product_required")
    conf = {t["code"]: t for t in cfg.tenders}.get(body.method)
    is_cash = conf is not None and conf["kind"] == "cash"
    is_points = conf is not None and conf["kind"] == "points"
    is_credit = conf is not None and conf["kind"] == "store_credit"
    allowed = is_cash
    if is_credit and sale is None:
        allowed = cfg.store_credit_refunds in ("always", "no_receipt")
    elif conf is not None and not is_cash and sale is not None:
        # A recorded method may only go back to where the money came from.
        used = set(
            session.scalars(
                select(SalePayment.method).where(
                    SalePayment.sale_id == sale.id, SalePayment.is_cash.is_(False)
                )
            )
        )
        allowed = body.method in used or (is_credit and cfg.store_credit_refunds == "always")
        if is_points:  # points go back only to a member who still exists (R21)
            allowed = allowed and _live_member(ctx, sale) is not None
    if conf is None or not allowed:
        raise ValidationFailed(
            "That refund method is not allowed here",
            code="method_not_allowed",
            details={"method": body.method},
        )
    refuse_card_text(reason)
    if is_credit:  # the reference is the new note's masked code, known once it is drawn
        return _Setup(store, cfg, sale, False, False, None, reason, is_store_credit=True)
    if conf["kind"] == "gift_card":
        assert sale is not None  # allowed only when the sale was paid by gift card
        card = _card_of_sale(ctx, sale, body)
        return _Setup(store, cfg, sale, False, False, mask_code(card.code), reason, card.id)
    # a points refund's reference is written with it ("N pts")
    reference = (
        None if is_cash or is_points else clean_tender_reference(conf, body.method, body.reference)
    )
    return _Setup(store, cfg, sale, is_cash, is_points, reference, reason)


def _card_of_sale(ctx: Ctx, sale: Sale, body: ReturnBody) -> StoredValueAccount:
    """The gift card a refund goes back to: one the sale was paid with, named by its code."""
    if body.code is None or not body.code.strip():
        raise ValidationFailed("A refund to a gift card needs its code", code="code_required")
    card = stored_value.find_or_miss(ctx, body.code)  # the shared limit (R29) first
    used = set(
        ctx.session.scalars(
            select(SalePayment.stored_value_account_id).where(
                SalePayment.sale_id == sale.id, SalePayment.method == body.method
            )
        )
    )
    if card is None or card.id not in used:
        raise ValidationFailed("That card did not pay for this sale", code="card_not_in_sale")
    return card


def _live_member(ctx: Ctx, sale: Sale) -> Customer | None:
    if sale.customer_id is None:
        return None
    customer = ctx.session.get(Customer, sale.customer_id)
    return customer if customer is not None and customer.deleted_at is None else None


def _history(ctx: Ctx, line_ids: list[UUID]) -> dict[UUID, tuple[int, int, int]]:
    """Per sale line: (quantity, refund, tax) already returned."""
    rows = ctx.session.execute(
        select(
            ReturnLine.sale_line_id,
            func.coalesce(func.sum(ReturnLine.quantity), 0),
            func.coalesce(func.sum(ReturnLine.refund_minor), 0),
            func.coalesce(func.sum(ReturnLine.tax_minor), 0),
        )
        .where(ReturnLine.sale_line_id.in_(line_ids))
        .group_by(ReturnLine.sale_line_id)
    ).all()
    return {r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in rows}


def _lock_sale(ctx: Ctx, sale: Sale) -> None:
    """Serialise the returns of one sale until the transaction ends.

    The brief asks for the sale lines FOR UPDATE, but sale_lines is insert-only for the app
    role (no UPDATE privilege, which FOR UPDATE needs), and widening that grant would defeat
    the insert-only guarantee. A transaction-scoped advisory lock keyed on the sale gives the
    same mutual exclusion; a hash collision only serialises two unrelated sales. It is taken
    once per transaction, before the counter, so it cannot deadlock.
    """
    ctx.session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"sale-returns:{sale.id}", 0)))
    )


def _sale_lines(ctx: Ctx, sale: Sale, *, lock: bool) -> dict[UUID, SaleLine]:
    if lock:
        _lock_sale(ctx, sale)  # then read what is already returned: READ COMMITTED sees it
    stmt = select(SaleLine).where(SaleLine.sale_id == sale.id).order_by(SaleLine.id)
    return {ln.id: ln for ln in ctx.session.scalars(stmt)}


def _plan(ctx: Ctx, body: ReturnBody, setup: _Setup, *, lock: bool) -> _Plan:
    inclusive = setup.store.prices_include_tax
    mode = rules.Rounding(setup.cfg.tax_rounding)
    planned: list[_Planned] = []
    if setup.sale is not None:
        sale_lines = _sale_lines(ctx, setup.sale, lock=lock)
        hist = _history(ctx, list(sale_lines))
        for ln in body.lines:
            assert ln.sale_line_id is not None
            sl = sale_lines.get(ln.sale_line_id)
            if sl is None:
                raise ValidationFailed(
                    "That line is not on this sale",
                    code="line_not_in_sale",
                    details={"sale_line_id": str(ln.sale_line_id)},
                )
            qty_before, refund_before, tax_before = hist.get(sl.id, (0, 0, 0))
            remaining = sl.quantity - qty_before
            if ln.quantity < 1 or ln.quantity > remaining:
                raise Conflict(
                    "More than is left to return on that line",
                    code="over_return",
                    details={"sale_line_id": str(sl.id), "remaining": remaining},
                )
            amount_before = refund_before - (0 if inclusive else tax_before)
            amount = rules.refund_share(
                line_amount_minor=sl.amount_minor,
                line_quantity=sl.quantity,
                returned_before=qty_before,
                refunded_before_minor=amount_before,
                returning=ln.quantity,
                mode=mode,
            )
            tax = rules.refund_share(
                line_amount_minor=sl.tax_minor,
                line_quantity=sl.quantity,
                returned_before=qty_before,
                refunded_before_minor=tax_before,
                returning=ln.quantity,
                mode=mode,
            )
            planned.append(
                _Planned(
                    sl.id,
                    sl.product_id,
                    ln.quantity,
                    sl.unit_price_minor,
                    amount if inclusive else amount + tax,
                    sl.tax_rate_bp,
                    tax,
                    ln.disposition,
                )
            )
    else:
        now = ctx.clock.now()
        for ln in body.lines:
            assert ln.product_id is not None
            product = ctx.session.get(Product, ln.product_id)
            if product is None:
                raise NotFound("Product not found")
            quantity = basket_service._quantity_ok(product.unit_type, ln.quantity)
            price = basket_service._price_of(ctx, product)
            rate = current_rate_bp(ctx.session, product.tax_class_id, now)
            if rate is None:
                raise Conflict(
                    "The product has no tax rate",
                    code="no_tax_rate",
                    details={"product_id": str(product.id)},
                )
            amount = rules.line_amount(
                unit_type=product.unit_type,  # type: ignore[arg-type]
                quantity=quantity,
                unit_price_minor=price,
                mode=mode,
            )
            tax = rules.line_tax(
                amount_minor=amount, rate_bp=rate, prices_include_tax=inclusive, mode=mode
            )
            planned.append(
                _Planned(
                    None,
                    product.id,
                    quantity,
                    price,
                    amount if inclusive else amount + tax,
                    rate,
                    tax,
                    ln.disposition,
                )
            )
    refund = sum(p.refund_minor for p in planned)
    if any(p.refund_minor > MAX_AMOUNT_MINOR for p in planned) or refund > MAX_AMOUNT_MINOR:
        raise ValidationFailed("The refund is too large", code="amount_invalid")
    return _Plan(planned, refund, sum(p.tax_minor for p in planned))


@dataclass
class RefundLimits:
    """How a sale's refunds may be paid: see `refund_limits`."""

    # what may still go out in cash or to recorded methods, together; None: no limit, nothing
    # was paid with a credit tender
    non_credit_max_minor: int | None
    methods: list[tuple[str, int]]  # each credit tender still open, with what may go back to it

    def excess(self, refund_minor: int) -> int:
        """How much of the refund is above the shared limit."""
        if self.non_credit_max_minor is None:
            return 0
        return max(0, refund_minor - self.non_credit_max_minor)

    def as_details(self) -> dict[str, Any]:
        return {
            "non_credit_max_minor": self.non_credit_max_minor,
            "methods": [{"method": m, "remaining_minor": left} for m, left in self.methods],
        }


def refund_limits(ctx: Ctx, sale: Sale) -> RefundLimits:
    """Refunds in cash and to recorded methods together are limited to the goods not paid with
    credit tenders, less every earlier refund of that kind: one a supervisor approved above the
    limit counts too, so the limit never grows back. Refunds to any credit tender, a new note
    for a sale not paid by note included, do not count: the value stays in the shop. What a
    credit tender may still take is what it paid less what went back to it, and never more than
    the goods not refunded yet. Reads only: call it under the per-sale lock for an answer that
    holds."""
    paid: dict[str, int] = {}
    cards: set[UUID] = set()
    for pay in ctx.session.scalars(
        select(SalePayment).where(SalePayment.sale_id == sale.id).order_by(SalePayment.id)
    ):
        if pay.method in CREDIT_TENDERS:
            paid[pay.method] = paid.get(pay.method, 0) + pay.amount_minor
            if pay.method == "gift_card" and pay.stored_value_account_id is not None:
                cards.add(pay.stored_value_account_id)
    if not paid:
        return RefundLimits(None, [])
    refunded: dict[str, int] = {
        method: int(amount)
        for method, amount in ctx.session.execute(
            select(Return.method, func.sum(Return.refund_minor))
            .where(Return.sale_id == sale.id)
            .group_by(Return.method)
        )
    }
    goods = sale.total_minor - sale.card_loads_minor
    other = sum(amount for method, amount in refunded.items() if method not in CREDIT_TENDERS)
    goods_left = goods - sum(refunded.values())
    cfg = get_checkout_settings(ctx.session, sale.store_id)
    configured = {t["code"] for t in cfg.tenders}
    methods = []
    for method, amount in paid.items():
        left = min(amount - refunded.get(method, 0), goods_left)
        if method == "store_credit" and cfg.store_credit_refunds == "always":
            left = goods_left
        usable = method in configured
        if method == "points":
            usable = usable and _live_member(ctx, sale) is not None
        elif method == "gift_card":
            usable = usable and _any_card_usable(ctx, cards)
        if usable and left > 0:
            methods.append((method, left))
    return RefundLimits(max(0, goods - sum(paid.values()) - other), methods)


def _any_card_usable(ctx: Ctx, card_ids: set[UUID]) -> bool:
    now = ctx.clock.now()
    for card in ctx.session.scalars(
        select(StoredValueAccount).where(StoredValueAccount.id.in_(card_ids))
    ):
        try:
            stored_value.refuse_unusable(card, now)
        except Conflict:
            continue
        return True
    return False


def _credit_as_cash_required(limits: RefundLimits) -> PermissionDenied:
    return PermissionDenied(
        "Paying out what was paid with a gift card, store credit or points needs approval",
        code="approval_required",
        details={"permission": str(Permission.REFUNDS_CREDIT_AS_CASH), **limits.as_details()},
    )


def _approve_credit_as_cash(
    ctx: Ctx, limits: RefundLimits, approval: ApprovalIn | None
) -> UUID | None:
    """authorize(refunds.credit_as_cash), whose refusal also says what may be refunded how."""
    try:
        return authorize(ctx, Permission.REFUNDS_CREDIT_AS_CASH, approval, escalate=True)
    except PermissionDenied as exc:
        if exc.code != "approval_required":
            raise
        raise _credit_as_cash_required(limits) from None


def _check_tender_cap(ctx: Ctx, sale: Sale, method: str, refund_minor: int) -> None:
    """Ruling F-4: a refund to a non-cash method is capped at what the sale took by that method
    less what earlier returns already sent back to it. Called under the per-sale lock, so the
    earlier returns read here are all of them; the preview calls it unlocked, to refuse before
    asking for an approval. Cash is only held by the shared limit (`refund_limits`)."""
    taken = ctx.session.scalar(
        select(func.coalesce(func.sum(SalePayment.amount_minor), 0)).where(
            SalePayment.sale_id == sale.id, SalePayment.method == method
        )
    )
    refunded = ctx.session.scalar(
        select(func.coalesce(func.sum(Return.refund_minor), 0)).where(
            Return.sale_id == sale.id, Return.method == method
        )
    )
    available = int(taken) - int(refunded)
    if refund_minor > available:
        raise Conflict(
            "That is more than the sale took by this method",
            code="refund_over_tender",
            details={"method": method, "available_minor": max(available, 0)},
        )


def _check_method_cap(ctx: Ctx, setup: _Setup, method: str, refund_minor: int) -> None:
    """The cap of a non-cash method of a receipted return; a credit note has none when the
    store's setting is `always`."""
    if setup.sale is None or setup.is_cash:
        return
    if setup.is_store_credit and setup.cfg.store_credit_refunds == "always":
        return
    _check_tender_cap(ctx, setup.sale, method, refund_minor)


def _shared_limits(ctx: Ctx, setup: _Setup) -> RefundLimits:
    """The limits a refund in cash or to a recorded method must keep; no limit for a refund to
    a credit tender or without a receipt."""
    to_credit = setup.is_points or setup.is_store_credit or setup.card_id is not None
    if setup.sale is None or to_credit:
        return RefundLimits(None, [])
    return refund_limits(ctx, setup.sale)


@dataclass
class _Points:
    account: LoyaltyAccount | None = None
    reversed: int = 0  # earned points taken back
    refunded: int = 0  # spent points given back


def _plan_points(ctx: Ctx, setup: _Setup, method: str, refund_minor: int, now: datetime) -> _Points:
    """The points this return moves, from the sale's own entries (whatever the rates are
    now), under the per-sale lock so every earlier return is counted. Reversal: the
    earned points' share by the money refunded out of the sale's total. Points refund: the
    spent points' share by the money sent back to `points` out of what points paid."""
    sale = setup.sale
    if sale is None or _live_member(ctx, sale) is None:
        return _Points()
    assert sale.customer_id is not None
    done = loyalty.sale_points(ctx.session, sale.id)
    refunded_before = int(
        ctx.session.scalar(
            select(func.coalesce(func.sum(Return.refund_minor), 0)).where(Return.sale_id == sale.id)
        )
    )
    reversed_ = points_share(
        done.get("earned", 0),
        sale.total_minor - sale.card_loads_minor,  # points were earned on the goods only
        refunded_before,
        refund_minor,
        done.get("reversed", 0),
    )
    refunded = 0
    if setup.is_points:
        taken = int(
            ctx.session.scalar(
                select(func.coalesce(func.sum(SalePayment.amount_minor), 0)).where(
                    SalePayment.sale_id == sale.id, SalePayment.method == method
                )
            )
        )
        to_points_before = int(
            ctx.session.scalar(
                select(func.coalesce(func.sum(Return.refund_minor), 0)).where(
                    Return.sale_id == sale.id, Return.method == method
                )
            )
        )
        refunded = points_share(
            done.get("redeemed", 0),
            taken,
            to_points_before,
            refund_minor,
            done.get("refunded", 0),
        )
    if not reversed_ and not refunded and not setup.is_points:
        return _Points()
    account = loyalty.lock_account(ctx.session, sale.customer_id, now)
    # Read the member again under the lock (R26/R27): a deletion committed meanwhile expired
    # the balance, so nothing is reversed and points cannot be refunded to it.
    customer = ctx.session.get(Customer, sale.customer_id)
    assert customer is not None
    ctx.session.refresh(customer)
    if customer.deleted_at is not None:
        if setup.is_points:
            raise ValidationFailed(
                "That refund method is not allowed here",
                code="method_not_allowed",
                details={"method": method},
            )
        return _Points()
    return _Points(account, reversed_, refunded)


def _post_points(ctx: Ctx, points: _Points, return_id: UUID, now: datetime) -> None:
    if points.account is None:
        return
    if points.refunded:
        loyalty.post(
            ctx.session, points.account, "refunded", points.refunded, now, return_id=return_id
        )
    if points.reversed:
        # may take the balance below zero: redemption is refused until it is positive again
        loyalty.post(
            ctx.session, points.account, "reversed", -points.reversed, now, return_id=return_id
        )


def _lock_card(ctx: Ctx, setup: _Setup, now: datetime) -> StoredValueAccount | None:
    """Lock the gift card a refund goes back to (after the points account) and refuse a
    blocked or expired one: the money would be lost on it."""
    if setup.card_id is None:
        return None
    card = stored_value.lock_accounts(ctx.session, {setup.card_id})[setup.card_id]
    stored_value.refuse_unusable(card, now)
    return card


def _open_note(ctx: Ctx, setup: _Setup, now: datetime) -> StoredValueAccount | None:
    """A refund to store credit: the new note (balance 0 until the return posts to it),
    owned by the sale's member if there is one still (R21); a no-receipt return has none."""
    if not setup.is_store_credit:
        return None
    member = _live_member(ctx, setup.sale) if setup.sale is not None else None
    return stored_value.open_store_credit(
        ctx,
        customer_id=member.id if member is not None else None,
        expiry_months=setup.cfg.store_credit_expiry_months,
        now=now,
    )


def _preview_refund(ctx: Ctx, body: ReturnBody, setup: _Setup) -> int:
    """The refund total from unlocked reads: only decides which approvals to ask for."""
    return _plan(ctx, body, setup, lock=False).refund_minor


def _preview_and_authorize(
    ctx: Ctx, body: ReturnBody, setup: _Setup
) -> tuple[UUID | None, bool, bool]:
    """Before any lock (the approval checks use their own session): refuse what cannot be done
    whoever approves it, then ask for the approvals. The one approval in the request must
    satisfy every permission it is needed for. Returns the approver, and whether
    refunds.large and refunds.credit_as_cash are cleared."""
    preview = _preview_refund(ctx, body, setup)
    _check_method_cap(ctx, setup, body.method, preview)
    limits = _shared_limits(ctx, setup)
    over_shared = limits.excess(preview) > 0
    if over_shared and body.approval is None:
        # Named before refunds.issue, so the supervisor sees what they are asked to approve.
        _approve_credit_as_cash(ctx, limits, None)
    issue_perm = Permission.REFUNDS_ISSUE if setup.sale else Permission.REFUNDS_NO_RECEIPT
    approver = authorize(ctx, issue_perm, body.approval)
    limit = setup.cfg.refund_limit_minor
    large_cleared = Permission.REFUNDS_LARGE in ctx.permissions
    large_approver: UUID | None = None
    if limit is not None and preview > limit:
        # escalate: a supervisor's valid PIN without refunds.large asks for a manager (M3)
        large_approver = authorize(ctx, Permission.REFUNDS_LARGE, body.approval, escalate=True)
        large_cleared = True
    credit_cleared = Permission.REFUNDS_CREDIT_AS_CASH in ctx.permissions
    credit_approver: UUID | None = None
    if over_shared:
        credit_approver = _approve_credit_as_cash(ctx, limits, body.approval)
        credit_cleared = True
    return large_approver or credit_approver or approver, large_cleared, credit_cleared


def create_return(ctx: Ctx, body: ReturnBody) -> tuple[Return, bool]:
    assert ctx.store_id is not None
    request_hash = _request_hash(body)
    # A late retry must get the stored return even after the shift closed, so look before any
    # lock (no shift needed). The locked re-check below stays.
    early = _by_key(ctx, body.idempotency_key)
    if early is not None:
        return _replay_or_conflict(ctx, early, request_hash)

    setup = _setup(ctx, body)
    try:
        approved_by, large_cleared, credit_cleared = _preview_and_authorize(ctx, body, setup)
    except DomainError:
        # The first request may have committed since the look above, leaving nothing to return
        # or using up a limit: its retry gets the stored return, not a refusal.
        if (found := _by_key(ctx, body.idempotency_key)) is not None:
            return _replay_or_conflict(ctx, found, request_hash)
        raise

    shift = require_own_shift(ctx, lock=True)
    existing = _by_key(ctx, body.idempotency_key)
    if existing is not None:
        return _replay_or_conflict(ctx, existing, request_hash)
    try:
        with ctx.session.begin_nested():
            ret = _write(
                ctx, body, request_hash, setup, shift, approved_by, large_cleared, credit_cleared
            )
    except DomainError:
        # Planned under the sale's lock: a request with this key from another till, whose shift
        # lock is not ours, may have committed while we waited for it.
        if (found := _by_key(ctx, body.idempotency_key)) is not None:
            return _replay_or_conflict(ctx, found, request_hash)
        raise
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != KEY_CONSTRAINT:
            raise
        # Another till raced us with the same key and committed first.
        found = _by_key(ctx, body.idempotency_key)
        if found is None:
            raise
        return _replay_or_conflict(ctx, found, request_hash)
    return ret, True


def _write(
    ctx: Ctx,
    body: ReturnBody,
    request_hash: str | None,
    setup: _Setup,
    shift: Any,
    approved_by: UUID | None,
    large_cleared: bool,
    credit_cleared: bool,
) -> Return:
    session = ctx.session
    store = setup.store
    # Plan again under the lock: the per-sale lock serialises returns of one sale, and what is
    # already returned is read only after it is held.
    plan = _plan(ctx, body, setup, lock=True)
    limit = setup.cfg.refund_limit_minor
    if limit is not None and plan.refund_minor > limit and not large_cleared:
        # 403 like any other approval request, so the till asks for one and retries (M2)
        raise PermissionDenied(
            "The refund grew past the limit; approval is required",
            code="approval_required",
            details={"permission": str(Permission.REFUNDS_LARGE)},
        )
    # Both again under the lock: another till may have refunded part of this sale meanwhile.
    _check_method_cap(ctx, setup, body.method, plan.refund_minor)
    limits = _shared_limits(ctx, setup)
    credit_as_cash = limits.excess(plan.refund_minor)
    if credit_as_cash > 0 and not credit_cleared:
        raise _credit_as_cash_required(limits)
    if (setup.is_store_credit or setup.card_id is not None) and plan.refund_minor <= 0:
        # a line sold for nothing: no money to put on a note or a card (cash pays 0)
        raise ValidationFailed("Nothing to put on a card or credit note", code="nothing_to_refund")
    if setup.is_cash:
        payout = rules.cash_due(plan.refund_minor, setup.cfg.cash_rounding_minor)
        rounding = payout - plan.refund_minor
    else:
        payout, rounding = 0, 0
    if payout > MAX_AMOUNT_MINOR:
        raise ValidationFailed("The refund is too large", code="amount_invalid")
    till = session.get(Till, shift.till_id)
    assert till is not None
    now = ctx.clock.now()
    # Counter lock: after the shift and sale-line locks, only once everything is validated.
    counter = session.execute(
        select(TillCounter)
        .where(TillCounter.till_id == till.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if counter is None:  # tills are created with one; the shift lock makes this race-free
        counter = TillCounter(till_id=till.id, next_receipt_number=1)
        session.add(counter)
        session.flush()
    number = counter.next_receipt_number
    points = _plan_points(ctx, setup, body.method, plan.refund_minor, now)
    card = _lock_card(ctx, setup, now)
    note = _open_note(ctx, setup, now)
    if note is not None:
        reference = mask_code(note.code)
    else:
        reference = f"{points.refunded} pts" if setup.is_points else setup.reference
    assert ctx.actor.user_id is not None
    ret = Return(
        store_id=store.id,
        till_id=till.id,
        shift_id=shift.id,
        sale_id=setup.sale.id if setup.sale else None,
        idempotency_key=body.idempotency_key,
        request_hash=request_hash,
        receipt_code=f"{till.code}-R{number:06d}",
        receipt_number=number,
        business_day=rules.business_day(now, store.timezone, store.business_day_cutoff),
        occurred_at=now,
        created_by=ctx.actor.user_id,
        approved_by=approved_by,
        refund_minor=plan.refund_minor,
        tax_minor=plan.tax_minor,
        method=body.method,
        is_cash=setup.is_cash,
        reference=reference,
        cash_rounding_minor=rounding,
        reason=setup.reason,
        stored_value_account_id=note.id if note is not None else None,
    )
    session.add(ret)
    session.flush()  # a key collision surfaces here, before any stock or counter change
    lock_product_keys(session, [p.product_id for p in plan.lines])
    for p in plan.lines:
        session.add(
            ReturnLine(
                return_id=ret.id,
                sale_line_id=p.sale_line_id,
                product_id=p.product_id,
                quantity=p.quantity,
                unit_price_minor=p.unit_price_minor,
                refund_minor=p.refund_minor,
                tax_rate_bp=p.tax_rate_bp,
                tax_minor=p.tax_minor,
                disposition=p.disposition,
            )
        )
    session.flush()
    # Sorted product order (then line order), like sales, so two tills never deadlock.
    ordered = sorted(enumerate(plan.lines), key=lambda x: (x[1].product_id, x[0]))
    for _, p in ordered:
        returned = record_movement(
            ctx,
            product_id=p.product_id,
            movement_type=MovementType.CUSTOMER_RETURN,
            quantity_delta=p.quantity,
            reason=None,
            reference=("return", ret.id),
        )
        if p.disposition == "waste":
            record_movement(
                ctx,
                product_id=p.product_id,
                movement_type=MovementType.DAMAGED,
                quantity_delta=-p.quantity,
                reason=WASTE_REASON,
                reference=("return", ret.id),
                wasted_return=returned,
            )
    if setup.is_cash and payout > 0:
        add_drawer_entry(
            ctx, shift, kind="refund", amount_minor=-payout, reference=("return", ret.id)
        )
    _post_points(ctx, points, ret.id, now)
    if card is not None:
        stored_value.post(session, card, "refunded", plan.refund_minor, now, return_id=ret.id)
    if note is not None:
        stored_value.issue_store_credit(ctx, note, plan.refund_minor, return_id=ret.id, now=now)
    counter.next_receipt_number = number + 1
    session.flush()
    audit.record(
        ctx,
        action="refund.issue" if setup.sale else "refund.no_receipt",
        entity_type="return",
        entity_id=ret.id,
        after={
            "receipt_code": ret.receipt_code,
            "till_id": str(till.id),
            "sale_id": str(setup.sale.id) if setup.sale else None,
            "refund_minor": ret.refund_minor,
            "tax_minor": ret.tax_minor,
            "method": ret.method,
            "cash_rounding_minor": ret.cash_rounding_minor,
            "credit_as_cash_minor": credit_as_cash,  # the amount above the shared limit
            "lines": len(plan.lines),
            "points": {"reversed": points.reversed, "refunded": points.refunded},
            "stored_value_account_id": note.id if note is not None else None,
        },
        reason=setup.reason,
        approved_by=approved_by,
    )
    return ret


def get_return(ctx: Ctx, return_id: UUID) -> Return:
    ret = ctx.session.get(Return, return_id)
    if ret is None or ret.store_id != ctx.store_id:
        raise NotFound("Return not found")
    return ret


def lines_of_return(ctx: Ctx, return_id: UUID) -> list[ReturnLine]:
    return list(
        ctx.session.scalars(
            select(ReturnLine).where(ReturnLine.return_id == return_id).order_by(ReturnLine.id)
        )
    )


@dataclass
class Returnable:
    line: SaleLine
    returned_quantity: int
    remaining_quantity: int


def returnable(ctx: Ctx, sale_id: UUID) -> tuple[list[Returnable], RefundLimits]:
    sale = get_sale(ctx, sale_id)
    lines = _sale_lines(ctx, sale, lock=False)
    hist: dict[UUID, tuple[int, int, int]] = defaultdict(
        lambda: (0, 0, 0), _history(ctx, list(lines))
    )
    out = [Returnable(ln, hist[ln.id][0], ln.quantity - hist[ln.id][0]) for ln in lines.values()]
    return sorted(out, key=lambda r: r.line.position), refund_limits(ctx, sale)
