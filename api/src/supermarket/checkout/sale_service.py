"""Completing a sale: an open basket becomes an immutable sale, atomically and idempotently.

Lock order (ruling L1, extended in Phase 3): the till's shift row, then the basket row (both
through `basket_service._begin`), then this till's `till_counters` row, then the basket's
markdown stickers in sorted id order, then the member's `loyalty_accounts` row, then every
gift card or store credit note the sale loads or is paid with (`stored_value_accounts`,
sorted id order), then the keys of the products sold (`lock_product_keys`, sorted id order: the
sale lines' foreign keys would lock them in basket order, against a catalogue import), then
stock inside `record_movement`. A manual sale takes `store_counters`, the products' keys, then
stock. The counter is locked and incremented only after every check has passed, so a refused
completion never consumes a receipt number; a sticker already sold, a points balance too small,
or a card that cannot take a load or pay, is refused right after its lock, before anything is
written.
After stock, last of all, queueing an e-mailed receipt share-locks the customer row
(`mail.outbox.recipient`). This step never waits (SKIP LOCKED; a locked row means no e-mail),
so taking it out of order cannot deadlock.

Gift card loads are not goods: the sale's `total_minor` includes them (`card_loads_minor`),
its amount, tax and lines do not, and only cash or recorded tenders may pay for them.
The whole write phase runs in a savepoint, so a failure part-way leaves nothing behind and
the basket open.

Stock units: a line's `quantity` is pieces for `each` products and grams for `weight` products,
which is also the unit Phase 1 stock balances use, so the SOLD movement is `-line.quantity`.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import groupby
from typing import NamedTuple
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.catalogue.models import Product
from supermarket.catalogue.service import lock_product_keys
from supermarket.checkout import basket_service, rules
from supermarket.checkout.basket_models import Basket, BasketLine
from supermarket.checkout.basket_pricing import PricedBasket, price_lines
from supermarket.checkout.sale_models import Sale, SaleDiscount, SaleLine, SalePayment
from supermarket.checkout.settings_models import CheckoutSettings
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.checkout.tills_models import Till, TillCounter
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.idempotency import hash_request
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.customers import loyalty
from supermarket.customers.loyalty_rules import points_earned, points_for_amount
from supermarket.customers.models import Customer, LoyaltyAccount
from supermarket.mail import outbox
from supermarket.pricing.markdown_models import Markdown, MarkdownLabel
from supermarket.pricing.tax_service import current_rate_bp
from supermarket.purchasing.counted import batches_now
from supermarket.shifts.models import Shift
from supermarket.shifts.service import add_drawer_entry
from supermarket.stock.models import StockBatch
from supermarket.stock.rules import MovementType
from supermarket.stock.service import lock_stock, record_movement
from supermarket.stored_value import service as stored_value
from supermarket.stored_value.models import (
    BasketCardLoad,
    SaleCardLoad,
    StoredValueAccount,
    live_loads,
)
from supermarket.stored_value.service import mask_code
from supermarket.stores.service import lock_counter

KEY_CONSTRAINT = "sales_idempotency_key_key"


class TenderBody(BaseModel):
    method: str
    amount_minor: int
    reference: str | None = None
    code: str | None = None  # a gift card or store credit tender's code (never stored in clear)


def _by_key(ctx: Ctx, key: UUID) -> Sale | None:
    return ctx.session.execute(
        select(Sale).where(Sale.idempotency_key == key).execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _sent_payments(tenders: list[TenderBody]) -> list[list[str | int]]:
    """How a sale is paid, whatever the order the payments were typed in: the amount per method,
    reference and card. Of a card's code only the part that receipts show: the hash must not be
    a way to find the rest."""
    amounts: dict[tuple[str, str, str], int] = {}
    for t in tenders:
        code = (t.code or "").strip().upper()
        paid_with = (t.method, (t.reference or "").strip(), mask_code(code) if code else "")
        amounts[paid_with] = amounts.get(paid_with, 0) + t.amount_minor
    return [[*paid_with, amount] for paid_with, amount in sorted(amounts.items())]


def _payments_hash(tenders: list[TenderBody]) -> str | None:
    """Of a till sale only the payments: its lines are the basket's, which its id names, and the
    expected total is what the till showed, not what the cashier decided."""
    return hash_request({"tenders": _sent_payments(tenders)})


def _replay_or_conflict(
    ctx: Ctx, sale: Sale, basket_id: UUID, request_hash: str | None
) -> tuple[Sale, bool]:
    if sale.basket_id != basket_id or sale.store_id != ctx.store_id:
        raise Conflict(
            "This idempotency key was used for another sale", code="idempotency_conflict"
        )
    if sale.request_hash not in (None, request_hash):
        # The till keeps one key for a basket, so this happens when the answer was lost and the
        # payments were typed again. The details let the till show how the basket was paid.
        raise Conflict(
            "This basket was already paid, in another way",
            code="idempotency_conflict",
            details={"sale_id": str(sale.id), "receipt_code": sale.receipt_code},
        )
    return sale, False


def clean_tender_reference(conf: dict, method: str, reference: str | None) -> str | None:
    """A non-cash tender's reference: required when the tender says so, never a card number.
    Shared with returns, so a refund is held to the same rules as the payment."""
    if reference is None or not reference.strip():
        if conf.get("requires_reference"):
            raise ValidationFailed(f"{method} needs a reference", code="reference_required")
        return None
    try:
        return rules.clean_reference(reference)
    except ValueError as exc:
        raise ValidationFailed("Invalid reference", code=str(exc)) from exc


@dataclass(frozen=True)
class Tenders:
    """Validated tenders: the settle inputs, the cleaned references (same order), the cash
    increment, and the points a points tender spends (with the amount they pay)."""

    inputs: list[rules.TenderIn]
    refs: list[str | None]
    increment: int
    points: int = 0
    points_minor: int = 0
    # per input (same order): the stored-value account a gift card or store credit tender
    # spends, else None
    accounts: tuple[UUID | None, ...] = ()

    @property
    def stored_minor(self) -> int:
        return sum(
            t.amount_minor for t, a in zip(self.inputs, self.accounts, strict=True) if a is not None
        )


def _points_of(cfg: CheckoutSettings, member: Customer | None, amount_minor: int) -> int:
    if member is None:
        raise ValidationFailed("Paying with points needs a member", code="customer_required")
    if not cfg.loyalty_enabled:
        raise ValidationFailed("Loyalty points are switched off", code="loyalty_disabled")
    try:
        return points_for_amount(amount_minor, cfg.redeem_points, cfg.redeem_value_minor)
    except ValueError as exc:
        raise ValidationFailed(
            "That amount is not a whole number of points", code="points_amount_invalid"
        ) from exc


def _card_of(ctx: Ctx, t: TenderBody, seen: set[UUID], kind: str) -> StoredValueAccount:
    """The gift card or store credit note (`kind`, the tender's kind) a tender names. Its
    status and balance are checked under its lock."""
    if t.code is None or not t.code.strip():
        raise ValidationFailed("A card tender needs the card's code", code="code_required")
    account = stored_value.find_or_miss(ctx, t.code)  # the shared limit (R29) first
    if account is None:
        raise NotFound("No card has this code", code="stored_value_unknown")
    if account.kind != kind:
        if kind == "gift_card":
            raise Conflict("That code is a store credit note", code="not_a_gift_card")
        raise Conflict("That code is a gift card, not store credit", code="not_store_credit")
    if account.id in seen:
        raise ValidationFailed(
            "The same card can pay only once in a sale", code="tender_duplicate_card"
        )
    seen.add(account.id)
    return account


def _resolve_tenders(
    ctx: Ctx, tenders: list[TenderBody], member: Customer | None, *, manual: bool = False
) -> Tenders:
    """Validate every tender against the store's configured methods. A points tender needs a
    live member (`member`) and loyalty switched on; its reference is "N pts". A gift card or
    store credit tender needs the card's code, of that kind; its reference is the masked
    code. A manual sale takes neither (R7)."""
    assert ctx.store_id is not None
    cfg = get_checkout_settings(ctx.session, ctx.store_id)
    configured = {t["code"]: t for t in cfg.tenders}
    inputs: list[rules.TenderIn] = []
    refs: list[str | None] = []
    accounts: list[UUID | None] = []
    seen: set[UUID] = set()
    points = points_minor = 0
    for t in tenders:
        conf = configured.get(t.method)
        if conf is None:
            raise ValidationFailed(
                f"Unknown tender: {t.method}", code="tender_unknown", details={"method": t.method}
            )
        if isinstance(t.amount_minor, bool) or not 0 < t.amount_minor <= MAX_AMOUNT_MINOR:
            raise ValidationFailed("Invalid tender amount", code="amount_invalid")
        is_cash = conf["kind"] == "cash"
        account_id: UUID | None = None
        if conf["kind"] == "points":
            spent = _points_of(cfg, member, t.amount_minor)
            points += spent
            points_minor += t.amount_minor
            ref: str | None = f"{spent} pts"
        elif conf["kind"] in ("gift_card", "store_credit"):
            if manual:
                raise ValidationFailed(
                    "A manual sale cannot be paid by gift card or store credit",
                    code="method_not_allowed",
                    details={"method": t.method},
                )
            card = _card_of(ctx, t, seen, conf["kind"])
            account_id = card.id
            ref = mask_code(card.code)
        else:
            ref = None if is_cash else clean_tender_reference(conf, t.method, t.reference)
        inputs.append(rules.TenderIn(t.method, is_cash, t.amount_minor))
        refs.append(ref)
        accounts.append(account_id)
    if sum(t.amount_minor for t in inputs) > MAX_AMOUNT_MINOR:
        raise ValidationFailed("The tenders add up to too much", code="amount_invalid")
    if points and points < cfg.min_redeem_points:
        raise ValidationFailed(
            f"At least {cfg.min_redeem_points} points must be used",
            code="points_below_minimum",
            details={"min_redeem_points": cfg.min_redeem_points},
        )
    return Tenders(inputs, refs, cfg.cash_rounding_minor, points, points_minor, tuple(accounts))


def complete_basket(
    ctx: Ctx,
    *,
    basket_id: UUID,
    idempotency_key: UUID,
    tenders: list[TenderBody],
    expected_total_minor: int,
) -> tuple[Sale, bool]:
    """`expected_total_minor` is the total the till showed. The basket is priced again here, at
    this moment, under the locks; if promotions starting or ending since then changed the total,
    nothing is written and the till is told the new total (409 total_changed). A replay of a
    stored sale is returned as it was, whatever the expected total; with other payments it is a
    409 idempotency_conflict."""
    request_hash = _payments_hash(tenders)
    # A late retry must get the stored sale even after the shift closed or changed hands, so
    # look before taking any lock (no shift needed). The locked re-check below stays.
    early = _by_key(ctx, idempotency_key)
    if early is not None:
        replayed = _replay_or_conflict(ctx, early, basket_id, request_hash)
        if early.till_id == ctx.till_id:
            return replayed
    shift, basket = basket_service._begin(ctx)
    existing = _by_key(ctx, idempotency_key)
    if existing is not None:
        return _replay_or_conflict(ctx, existing, basket_id, request_hash)
    if basket is None or basket.id != basket_id:
        raise Conflict("The till's open basket is not that basket", code="basket_changed")

    lines = basket_service.live_lines(basket_service.lines_of(ctx.session, basket.id))
    loads = live_loads(ctx.session, basket.id)
    if not lines and not loads:
        raise ValidationFailed("The basket is empty", code="basket_empty")
    # One moment for the whole sale: it is priced at, and stamped with, the same `now`, so
    # repricing the stored sale at its occurred_at gives the same result. Members-only
    # promotions apply when the basket has a member.
    now = ctx.clock.now()
    member = basket_service.member_of(ctx.session, basket)  # a deleted one counts as absent
    priced = price_lines(ctx, lines, at=now, is_member=member is not None)
    totals = priced.totals
    loads_minor = basket_service.loads_total(loads)
    total = totals.total_minor + loads_minor  # what the customer pays: goods and card loads
    if total != expected_total_minor:
        raise Conflict(
            "The total changed: a promotion started or ended",
            code="total_changed",
            details={"total_minor": total},
        )
    paid = _resolve_tenders(ctx, tenders, member)
    if {ld.account_id for ld in loads} & {a for a in paid.accounts if a is not None}:
        raise ValidationFailed(
            "A card loaded in this sale cannot also pay for it", code="tender_duplicate_card"
        )
    # Stored value pays for goods only: a card load is paid by cash or a recorded tender.
    if loads and paid.stored_minor + paid.points_minor > totals.total_minor:
        raise ValidationFailed(
            "A gift card, store credit or points cannot pay for a gift card load",
            code="stored_value_for_card_load",
            details={"goods_total_minor": totals.total_minor},
        )
    try:
        # No tenders settle a total of 0 (all free); the basket has a live line, checked above.
        settlement = rules.settle(total, paid.inputs, paid.increment)
    except rules.TenderError as exc:
        raise ValidationFailed("The tenders do not settle the sale", code=exc.code) from exc

    try:
        with ctx.session.begin_nested():
            sale = _write(
                ctx,
                shift,
                basket,
                priced,
                loads,
                settlement,
                paid,
                idempotency_key,
                request_hash,
                now,
                member,
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != KEY_CONSTRAINT:
            raise
        # Another till raced us with the same key and committed first.
        found = _by_key(ctx, idempotency_key)
        if found is None:
            raise
        return _replay_or_conflict(ctx, found, basket_id, request_hash)
    return sale, True


def _add_payments(
    session: Session,
    sale_id: UUID,
    inputs: list[rules.TenderIn],
    refs: list[str | None],
    settlement: rules.Settlement,
    accounts: tuple[UUID | None, ...] = (),
) -> None:
    """One row per non-cash tender, and one cash row holding the cash applied (not tendered)."""
    for i, (t, ref) in enumerate(zip(inputs, refs, strict=True)):
        if not t.is_cash:
            session.add(
                SalePayment(
                    sale_id=sale_id,
                    method=t.method,
                    is_cash=False,
                    amount_minor=t.amount_minor,
                    reference=ref,
                    stored_value_account_id=accounts[i] if accounts else None,
                )
            )
    if any(t.is_cash for t in inputs):
        session.add(
            SalePayment(
                sale_id=sale_id,
                method="cash",
                is_cash=True,
                amount_minor=settlement.cash_applied_minor,
            )
        )


class Sold(NamedTuple):
    product_id: UUID
    position: int
    quantity: int
    batch_id: UUID | None = None  # the batch its markdown sticker was made from


def _by_batch(ctx: Ctx, product_id: UUID, lines: list[Sold]) -> list[Sold]:
    """A product's lines, each sticker with the batch that keeps its goods now, in the order in
    which they draw. First the stickers their own batch can serve, so that no other line empties
    it before them; then those it serves in part; then the lines without a batch, or with one
    that is empty."""
    named = {ln.batch_id for ln in lines if ln.batch_id is not None}
    if not named:
        return lines
    # Read under the lock: a correction may just have moved a batch to its right date.
    lock_stock(ctx, [product_id])
    kept_in = batches_now(ctx.session, named)
    left = {
        batch_id: quantity
        for batch_id, quantity in ctx.session.execute(
            select(StockBatch.id, StockBatch.quantity_remaining).where(
                StockBatch.id.in_([b for b in kept_in.values() if b is not None]),
                StockBatch.quantity_remaining > 0,
            )
        )
    }
    served: list[Sold] = []
    in_part: list[Sold] = []
    others: list[Sold] = []
    for ln in lines:
        batch_id = kept_in[ln.batch_id] if ln.batch_id is not None else None
        if batch_id is None or not left.get(batch_id):
            others.append(ln._replace(batch_id=None))
        elif ln.quantity <= left[batch_id]:
            left[batch_id] -= ln.quantity
            served.append(ln._replace(batch_id=batch_id))
        else:
            in_part.append(ln._replace(batch_id=batch_id))
    return served + in_part + others


def _sell_stock(ctx: Ctx, sale_id: UUID, items: list[Sold]) -> None:
    """One SOLD movement per line, in sorted product order (then `_by_batch`, else position):
    two writers selling the same products in opposite orders must take the product and balance
    locks in the same order, or they deadlock."""
    ordered = sorted(items, key=lambda ln: (ln.product_id, ln.position))
    for product_id, lines in groupby(ordered, key=lambda ln: ln.product_id):
        for ln in _by_batch(ctx, product_id, list(lines)):
            record_movement(
                ctx,
                product_id=product_id,
                movement_type=MovementType.SOLD,
                quantity_delta=-ln.quantity,
                reason=None,
                reference=("sale", sale_id),
                batch_id=ln.batch_id,
            )


def _sticker_batches(session: Session, stickers: list[MarkdownLabel]) -> dict[UUID, UUID]:
    """Per sticker, the batch it was made from. One without a batch is left out."""
    if not stickers:
        return {}
    return {
        label_id: batch_id
        for label_id, batch_id in session.execute(
            select(MarkdownLabel.id, Markdown.batch_id)
            .join(Markdown, Markdown.id == MarkdownLabel.markdown_id)
            .where(
                MarkdownLabel.id.in_([label.id for label in stickers]),
                Markdown.batch_id.is_not(None),
            )
        )
    }


def _lock_stickers(session: Session, lines: list[BasketLine]) -> list[MarkdownLabel]:
    """Lock the basket's markdown stickers (sorted id order, after the till counter) and refuse
    the sale if one was sold or cancelled meanwhile: a photocopied sticker on another till."""
    ids = sorted({ln.markdown_label_id for ln in lines if ln.markdown_label_id is not None})
    if not ids:
        return []
    labels = list(
        session.scalars(
            select(MarkdownLabel)
            .where(MarkdownLabel.id.in_(ids))
            .order_by(MarkdownLabel.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for label in labels:
        if label.sold_sale_id is not None:
            raise Conflict(
                "A markdown sticker in the basket has already been sold",
                code="markdown_used",
                details={"markdown_label_id": str(label.id)},
            )
        if label.voided_at is not None:
            raise Conflict(
                "A markdown sticker in the basket was cancelled",
                code="markdown_void",
                details={"markdown_label_id": str(label.id)},
            )
    return labels


def _lock_points(
    ctx: Ctx, member: Customer | None, paid: Tenders, now: datetime
) -> LoyaltyAccount | None:
    """Lock the member's points account (after the stickers) when the sale earns or spends
    points, and refuse a points tender the balance cannot cover. Read the member again under
    the lock: a deletion committed meanwhile expired the balance and stops earning."""
    if member is None:
        return None
    assert ctx.store_id is not None
    cfg = get_checkout_settings(ctx.session, ctx.store_id)
    if not cfg.loyalty_enabled and not paid.points:
        return None
    account = loyalty.lock_account(ctx.session, member.id, now)
    ctx.session.refresh(member)
    live = member.deleted_at is None
    if paid.points and (not live or account.balance < paid.points):
        raise Conflict(
            "The member does not have enough points",
            code="points_insufficient",
            details={"balance": account.balance},
        )
    return account if live else None


def _post_points(
    ctx: Ctx, account: LoyaltyAccount | None, sale: Sale, paid: Tenders, now: datetime
) -> int:
    """Spend the points tender, then earn on the goods total (card loads earn nothing) less
    what points paid (before cash rounding). Returns the points earned."""
    if account is None:
        return 0
    cfg = get_checkout_settings(ctx.session, sale.store_id)
    if paid.points:
        loyalty.post(ctx.session, account, "redeemed", -paid.points, now, sale_id=sale.id)
    earned = 0
    if cfg.loyalty_enabled:
        earned = points_earned(
            sale.total_minor - sale.card_loads_minor - paid.points_minor,
            cfg.earn_points,
            cfg.earn_per_minor,
        )
    if earned > 0:
        loyalty.post(ctx.session, account, "earned", earned, now, sale_id=sale.id)
    return earned


def _lock_stored_value(
    ctx: Ctx, loads: list[BasketCardLoad], paid: Tenders, now: datetime
) -> dict[UUID, StoredValueAccount]:
    """Lock every card the sale loads or is paid with (sorted id order, after the points
    account) and refuse the sale, before anything is written, if a card cannot take its load
    or cannot pay its tender."""
    tendered = {
        a: t.amount_minor for t, a in zip(paid.inputs, paid.accounts, strict=True) if a is not None
    }
    cards = stored_value.lock_accounts(ctx.session, {ld.account_id for ld in loads} | set(tendered))
    if not loads and not tendered:
        return cards
    assert ctx.store_id is not None
    cfg = get_checkout_settings(ctx.session, ctx.store_id)
    for ld in loads:
        card = cards[ld.account_id]
        if card.status == "blocked":
            raise Conflict("A card in the basket is blocked", code="stored_value_blocked")
        if card.status == "active":
            if not cfg.gift_card_reload:
                raise Conflict("Gift cards cannot be reloaded here", code="reload_disabled")
            if card.expires_at is not None and card.expires_at <= now:
                raise Conflict("A card in the basket has expired", code="stored_value_expired")
        if (
            ld.amount_minor < cfg.gift_card_min_load_minor
            or card.balance_minor + ld.amount_minor > cfg.gift_card_max_balance_minor
        ):
            raise ValidationFailed(
                "A load is below the minimum or takes the card over its maximum",
                code="load_invalid",
                details={
                    "min_load_minor": cfg.gift_card_min_load_minor,
                    "max_balance_minor": cfg.gift_card_max_balance_minor,
                },
            )
    for account_id, amount in tendered.items():
        card = cards[account_id]
        stored_value.refuse_unusable(card, now)
        if card.balance_minor < amount:
            raise Conflict(
                "The card does not hold enough",
                code="stored_value_insufficient",
                details={"balance_minor": card.balance_minor},
            )
    return cards


def _post_stored_value(
    ctx: Ctx,
    cards: dict[UUID, StoredValueAccount],
    loads: list[BasketCardLoad],
    paid: Tenders,
    sale: Sale,
    now: datetime,
) -> None:
    """Activate or load each card (an `issued` or `loaded` entry), record the loads, and
    spend each gift card or store credit tender (a `redeemed` entry)."""
    session = ctx.session
    if loads:
        assert ctx.store_id is not None
        months = get_checkout_settings(session, ctx.store_id).gift_card_expiry_months
    for ld in loads:
        card = cards[ld.account_id]
        if card.status == "inactive":
            card.status = "active"
            card.activated_at = now
            card.expires_at = stored_value.add_months(now, months) if months else None
            stored_value.post(session, card, "issued", ld.amount_minor, now, sale_id=sale.id)
        else:
            stored_value.post(session, card, "loaded", ld.amount_minor, now, sale_id=sale.id)
        session.add(
            SaleCardLoad(
                sale_id=sale.id, account_id=card.id, amount_minor=ld.amount_minor, created_at=now
            )
        )
    for t, account_id in zip(paid.inputs, paid.accounts, strict=True):
        if account_id is not None:
            stored_value.post(
                session, cards[account_id], "redeemed", -t.amount_minor, now, sale_id=sale.id
            )
    session.flush()


def _write(
    ctx: Ctx,
    shift: Shift,
    basket: Basket,
    priced: PricedBasket,
    loads: list[BasketCardLoad],
    settlement: rules.Settlement,
    paid: Tenders,
    key: UUID,
    request_hash: str | None,
    now: datetime,
    member: Customer | None,
) -> Sale:
    """`now` is the moment the basket was priced at; the sale is stamped with it.
    `member` is the basket's member (None if none, or deleted since attaching)."""
    session = ctx.session
    inputs, refs = paid.inputs, paid.refs
    totals = priced.totals
    lines = [p.line for p in priced.lines]
    store = basket_service._store(ctx)
    mode = basket_service.rounding_mode(ctx)
    till = session.get(Till, shift.till_id)
    assert till is not None
    # Counter lock: after the shift and basket locks, only once everything is validated.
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
    stickers = _lock_stickers(session, lines)
    account = _lock_points(ctx, member, paid, now)
    cards = _lock_stored_value(ctx, loads, paid, now)
    if member is not None and member.deleted_at is not None:
        member = None  # deleted since the basket was priced (R21): the sale has no member

    # A sale line is stored at its net amount (after promotions), its tax computed on that;
    # its discount is everything off the original price: override, label and promotions.
    sale_lines: list[SaleLine] = []
    for p in priced.lines:
        ln = p.line
        tax = rules.line_tax(
            amount_minor=p.net_minor,
            rate_bp=ln.tax_rate_bp,
            prices_include_tax=store.prices_include_tax,
            mode=mode,
        )
        sale_lines.append(
            SaleLine(
                position=ln.position,
                product_id=ln.product_id,
                sku=ln.sku,
                name=ln.name,
                unit_type=ln.unit_type,
                quantity=ln.quantity,
                unit_price_minor=ln.unit_price_minor,
                original_price_minor=ln.original_price_minor,
                price_source=ln.price_source,
                amount_minor=p.net_minor,
                discount_minor=max(0, basket_service.original_amount(ln, mode) - p.net_minor),
                tax_class_code=ln.tax_class_code,
                tax_rate_bp=ln.tax_rate_bp,
                tax_minor=tax,
            )
        )
    assert sum(sl.tax_minor for sl in sale_lines) == totals.tax_minor

    sale = Sale(
        store_id=store.id,
        till_id=till.id,
        shift_id=shift.id,
        basket_id=basket.id,
        idempotency_key=key,
        request_hash=request_hash,
        receipt_code=f"{till.code}-{number:06d}",
        receipt_number=number,
        business_day=rules.business_day(now, store.timezone, store.business_day_cutoff),
        occurred_at=now,
        recorded_at=now,
        cashier_id=basket_service._user(ctx),
        amount_minor=totals.amount_minor,
        tax_minor=totals.tax_minor,
        total_minor=totals.total_minor + basket_service.loads_total(loads),
        card_loads_minor=basket_service.loads_total(loads),
        discount_minor=sum(sl.discount_minor for sl in sale_lines),
        cash_rounding_minor=settlement.rounding_minor,
        cash_tendered_minor=settlement.cash_tendered_minor,
        change_minor=settlement.change_minor,
        customer_id=member.id if member else None,
    )
    session.add(sale)
    session.flush()  # a key collision surfaces here, before any stock or counter change
    lock_product_keys(session, [sl.product_id for sl in sale_lines])
    for sl in sale_lines:
        sl.sale_id = sale.id
        session.add(sl)
    session.flush()
    _add_discounts(session, sale.id, priced, sale_lines)
    _add_payments(session, sale.id, inputs, refs, settlement, paid.accounts)
    session.flush()
    _post_stored_value(ctx, cards, loads, paid, sale, now)
    batches = _sticker_batches(session, stickers)
    _sell_stock(
        ctx,
        sale.id,
        [
            Sold(ln.product_id, ln.position, ln.quantity, batches.get(ln.markdown_label_id))
            for ln in lines
        ],
    )
    if any(t.is_cash for t in inputs) and settlement.cash_applied_minor > 0:
        add_drawer_entry(
            ctx,
            shift,
            kind="sale",
            amount_minor=settlement.cash_applied_minor,
            reference=("sale", sale.id),
        )
    for label in stickers:
        label.sold_sale_id = sale.id
        label.sold_at = now
    earned = _post_points(ctx, account, sale, paid, now)
    basket.status = "completed"
    basket.sale_id = sale.id
    basket.closed_at = now
    counter.next_receipt_number = number + 1
    session.flush()
    audit.record(
        ctx,
        action="sale.complete",
        entity_type="sale",
        entity_id=sale.id,
        after={
            "receipt_code": sale.receipt_code,
            "occurred_at": sale.occurred_at,  # the moment the sale was priced at
            "total_minor": sale.total_minor,
            "tax_minor": sale.tax_minor,
            "discount_minor": sale.discount_minor,
            "cash_rounding_minor": sale.cash_rounding_minor,
            "cash_tendered_minor": sale.cash_tendered_minor,
            "change_minor": sale.change_minor,
            "lines": len(sale_lines),
            "customer_id": sale.customer_id,
            "points": {"redeemed": paid.points, "earned": earned},
            "card_loads_minor": sale.card_loads_minor,
            "card_loads": [
                {"code": mask_code(cards[ld.account_id].code), "amount_minor": ld.amount_minor}
                for ld in loads
            ],
            "gift_cards": [
                {"code": mask_code(cards[a].code), "amount_minor": t.amount_minor}
                for t, a in zip(paid.inputs, paid.accounts, strict=True)
                if a is not None
            ],
            "promotions": [
                {"promotion_id": str(a.promotion_id), "saving_minor": a.saving_minor}
                for a in priced.applied
            ],
        },
    )
    outbox.enqueue_receipt(ctx, sale)  # in this transaction: a rolled-back sale queues nothing
    return sale


def _add_discounts(
    session: Session, sale_id: UUID, priced: PricedBasket, sale_lines: list[SaleLine]
) -> None:
    """One row per line per promotion, in application order (a promotion's rows together, its
    lines in position order), so receipts and reports can list them as they were applied."""
    sale_line_of = {p.line.id: sl for p, sl in zip(priced.lines, sale_lines, strict=True)}
    discount_of = {
        (p.line.id, a.promotion_id): a.discount_minor for p in priced.lines for a in p.applications
    }
    for applied in priced.applied:
        for line_id in applied.line_ids:
            session.add(
                SaleDiscount(
                    sale_id=sale_id,
                    sale_line_id=sale_line_of[line_id].id,
                    promotion_id=applied.promotion_id,
                    name=dict(applied.name),
                    kind=applied.kind,
                    discount_minor=discount_of[(line_id, applied.promotion_id)],
                )
            )


MANUAL_WINDOW = timedelta(days=14)
NOTE_MAX = 500


class ManualLineBody(BaseModel):
    product_id: UUID
    quantity: int
    unit_price_minor: int


class ManualSaleBody(BaseModel):
    idempotency_key: UUID
    occurred_at: AwareDatetime
    till_id: UUID | None = None
    lines: list[ManualLineBody] = Field(min_length=1, max_length=200)
    tenders: list[TenderBody] = Field(max_length=10)
    note: str = Field(max_length=2000)


def _slip_hash(body: ManualSaleBody) -> str | None:
    return hash_request(
        {
            "occurred_at": body.occurred_at.astimezone(UTC).isoformat(),
            "till_id": str(body.till_id) if body.till_id else None,
            "lines": [ln.model_dump(mode="json") for ln in body.lines],
            "tenders": _sent_payments(body.tenders),
            "note": body.note.strip(),
        }
    )


def _manual_replay_or_conflict(ctx: Ctx, sale: Sale, request_hash: str | None) -> tuple[Sale, bool]:
    same = sale.request_hash in (None, request_hash)
    if sale.is_manual and sale.store_id == ctx.store_id and same:
        return sale, False
    raise Conflict("This idempotency key was used for another sale", code="idempotency_conflict")


def _clean_note(text: str) -> str:
    note = text.strip()
    if not note:
        raise ValidationFailed("A note is required", code="note_required")
    if len(note) > NOTE_MAX:
        raise ValidationFailed(f"The note is at most {NOTE_MAX} characters", code="note_invalid")
    if rules.contains_card_number(note):
        raise ValidationFailed("The note must not contain a card number", code="card_number")
    return note


def create_manual_sale(ctx: Ctx, body: ManualSaleBody) -> tuple[Sale, bool]:
    """Type in a paper slip after the fact. Same idempotency, tender and stock rules as a till
    sale, but no shift, basket, till counter or drawer entry (the cash was counted on paper)."""
    assert ctx.store_id is not None
    request_hash = _slip_hash(body)
    early = _by_key(ctx, body.idempotency_key)
    if early is not None:
        return _manual_replay_or_conflict(ctx, early, request_hash)

    now = ctx.clock.now()
    if not now - MANUAL_WINDOW <= body.occurred_at <= now:
        raise ValidationFailed(
            "The sale must have happened in the last 14 days, and not in the future",
            code="occurred_at_out_of_range",
        )
    note = _clean_note(body.note)
    if body.till_id is not None and (
        ctx.session.scalar(
            select(Till.id).where(Till.id == body.till_id, Till.store_id == ctx.store_id)
        )
        is None
    ):
        raise NotFound("Till not found", code="till_not_found")

    store = basket_service._store(ctx)
    mode = basket_service.rounding_mode(ctx)
    planned: list[tuple[int, ManualLineBody, Product, int, int, int]] = []
    for position, ln in enumerate(body.lines, start=1):
        product = ctx.session.get(Product, ln.product_id)
        if product is None:
            raise NotFound("Product not found", code="product_not_found")
        quantity = basket_service._quantity_ok(product.unit_type, ln.quantity)
        if (
            isinstance(ln.unit_price_minor, bool)
            or not 1 <= ln.unit_price_minor <= MAX_AMOUNT_MINOR
        ):
            raise ValidationFailed("Unit price out of range", code="amount_invalid")
        amount = basket_service._amount_ok(
            rules.line_amount(
                unit_type=product.unit_type,  # type: ignore[arg-type]
                quantity=quantity,
                unit_price_minor=ln.unit_price_minor,
                mode=mode,
            )
        )
        rate = current_rate_bp(ctx.session, product.tax_class_id, body.occurred_at)
        if rate is None:
            raise Conflict(
                f"{product.sku} has no tax rate at that time",
                code="no_tax_rate",
                details={"sku": product.sku},
            )
        planned.append((position, ln, product, quantity, amount, rate))
    totals = rules.basket_totals(
        [rules.TaxedLine(amount, rate) for *_, amount, rate in planned],
        prices_include_tax=store.prices_include_tax,
        mode=mode,
    )
    # R7: no member on a manual sale, so a points tender is refused (customer_required), and
    # no gift card or store credit (method_not_allowed)
    paid = _resolve_tenders(ctx, body.tenders, None, manual=True)
    inputs, refs = paid.inputs, paid.refs
    try:
        settlement = rules.settle(totals.total_minor, inputs, paid.increment)
    except rules.TenderError as exc:
        raise ValidationFailed("The tenders do not settle the sale", code=exc.code) from exc

    try:
        with ctx.session.begin_nested():
            sale = _write_manual(
                ctx, body, request_hash, note, planned, totals, settlement, inputs, refs, mode, now
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != KEY_CONSTRAINT:
            raise
        found = _by_key(ctx, body.idempotency_key)
        if found is None:
            raise
        return _manual_replay_or_conflict(ctx, found, request_hash)
    return sale, True


def _write_manual(
    ctx: Ctx,
    body: ManualSaleBody,
    request_hash: str | None,
    note: str,
    planned: list[tuple[int, ManualLineBody, Product, int, int, int]],
    totals: rules.Totals,
    settlement: rules.Settlement,
    inputs: list[rules.TenderIn],
    refs: list[str | None],
    mode: rules.Rounding,
    now: datetime,
) -> Sale:
    session = ctx.session
    store = basket_service._store(ctx)
    # Everything is validated: only now lock the store's counter.
    counter = lock_counter(session, store.id)
    number = counter.next_manual_number

    sale_lines = [
        SaleLine(
            position=position,
            product_id=product.id,
            sku=product.sku,
            name=dict(product.name),
            unit_type=product.unit_type,
            quantity=quantity,
            unit_price_minor=ln.unit_price_minor,
            original_price_minor=ln.unit_price_minor,
            price_source="manual",
            amount_minor=amount,
            discount_minor=0,
            tax_class_code=product.tax_class.code,
            tax_rate_bp=rate,
            tax_minor=rules.line_tax(
                amount_minor=amount,
                rate_bp=rate,
                prices_include_tax=store.prices_include_tax,
                mode=mode,
            ),
        )
        for position, ln, product, quantity, amount, rate in planned
    ]
    assert sum(sl.tax_minor for sl in sale_lines) == totals.tax_minor
    sale = Sale(
        store_id=store.id,
        till_id=body.till_id,
        idempotency_key=body.idempotency_key,
        request_hash=request_hash,
        receipt_code=f"M-{number:06d}",
        business_day=rules.business_day(
            body.occurred_at, store.timezone, store.business_day_cutoff
        ),
        occurred_at=body.occurred_at,
        recorded_at=now,
        cashier_id=basket_service._user(ctx),
        amount_minor=totals.amount_minor,
        tax_minor=totals.tax_minor,
        total_minor=totals.total_minor,
        card_loads_minor=0,
        discount_minor=0,
        cash_rounding_minor=settlement.rounding_minor,
        cash_tendered_minor=settlement.cash_tendered_minor,
        change_minor=settlement.change_minor,
        is_manual=True,
        manual_note=note,
    )
    session.add(sale)
    session.flush()  # a key collision surfaces here, before any stock or counter change
    lock_product_keys(session, [sl.product_id for sl in sale_lines])
    for sl in sale_lines:
        sl.sale_id = sale.id
        session.add(sl)
    _add_payments(session, sale.id, inputs, refs, settlement)
    session.flush()
    _sell_stock(ctx, sale.id, [Sold(sl.product_id, sl.position, sl.quantity) for sl in sale_lines])
    counter.next_manual_number = number + 1
    session.flush()
    audit.record(
        ctx,
        action="sale.manual",
        entity_type="sale",
        entity_id=sale.id,
        after={
            "receipt_code": sale.receipt_code,
            "total_minor": sale.total_minor,
            "tax_minor": sale.tax_minor,
            "cash_rounding_minor": sale.cash_rounding_minor,
            "occurred_at": sale.occurred_at,
            "note": note,
            "lines": len(sale_lines),
        },
    )
    return sale


def get_sale(ctx: Ctx, sale_id: UUID) -> Sale:
    sale = ctx.session.get(Sale, sale_id)
    if sale is None or sale.store_id != ctx.store_id:
        raise NotFound("Sale not found")
    return sale


def find_by_receipt(ctx: Ctx, receipt_code: str) -> Sale:
    sale = ctx.session.execute(
        select(Sale).where(Sale.store_id == ctx.store_id, Sale.receipt_code == receipt_code)
    ).scalar_one_or_none()
    if sale is None:
        raise NotFound("Sale not found")
    return sale


def lines_of_sale(ctx: Ctx, sale_id: UUID) -> list[SaleLine]:
    return list(
        ctx.session.scalars(
            select(SaleLine).where(SaleLine.sale_id == sale_id).order_by(SaleLine.position)
        )
    )


def payments_of_sale(ctx: Ctx, sale_id: UUID) -> list[SalePayment]:
    return list(
        ctx.session.scalars(
            select(SalePayment).where(SalePayment.sale_id == sale_id).order_by(SalePayment.id)
        )
    )
