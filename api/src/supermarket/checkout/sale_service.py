"""Completing a sale: an open basket becomes an immutable sale, atomically and idempotently.

Lock order (ruling L1): the till's shift row, then the basket row (both through
`basket_service._begin`), then this till's `till_counters` row, then stock inside
`record_movement`. The counter is locked and incremented only after every check has passed, so
a refused completion never consumes a receipt number; the whole write phase runs in a savepoint,
so a failure part-way leaves nothing behind and the basket open.

Stock units: a line's `quantity` is pieces for `each` products and grams for `weight` products,
which is also the unit Phase 1 stock balances use, so the SOLD movement is `-line.quantity`.
"""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from supermarket.audit import service as audit
from supermarket.checkout import basket_service, rules
from supermarket.checkout.basket_models import Basket
from supermarket.checkout.sale_models import Sale, SaleLine, SalePayment
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.checkout.tills_models import Till, TillCounter
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.shifts.models import Shift
from supermarket.shifts.service import add_drawer_entry
from supermarket.stock.rules import MovementType
from supermarket.stock.service import record_movement

KEY_CONSTRAINT = "sales_idempotency_key_key"


class TenderBody(BaseModel):
    method: str
    amount_minor: int
    reference: str | None = None


def _by_key(ctx: Ctx, key: UUID) -> Sale | None:
    return ctx.session.execute(
        select(Sale).where(Sale.idempotency_key == key).execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _replay_or_conflict(ctx: Ctx, sale: Sale, basket_id: UUID) -> tuple[Sale, bool]:
    if sale.basket_id == basket_id and sale.store_id == ctx.store_id:
        return sale, False
    raise Conflict("This idempotency key was used for another sale", code="idempotency_conflict")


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


def _resolve_tenders(
    ctx: Ctx, tenders: list[TenderBody]
) -> tuple[list[rules.TenderIn], list[str | None], int]:
    """Validate every tender against the store's configured methods. Returns the settle
    inputs, the cleaned references (same order) and the cash increment."""
    assert ctx.store_id is not None
    cfg = get_checkout_settings(ctx.session, ctx.store_id)
    configured = {t["code"]: t for t in cfg.tenders}
    inputs: list[rules.TenderIn] = []
    refs: list[str | None] = []
    for t in tenders:
        conf = configured.get(t.method)
        if conf is None:
            raise ValidationFailed(
                f"Unknown tender: {t.method}", code="tender_unknown", details={"method": t.method}
            )
        if isinstance(t.amount_minor, bool) or not 0 < t.amount_minor <= MAX_AMOUNT_MINOR:
            raise ValidationFailed("Invalid tender amount", code="amount_invalid")
        is_cash = conf["kind"] == "cash"
        ref = None if is_cash else clean_tender_reference(conf, t.method, t.reference)
        inputs.append(rules.TenderIn(t.method, is_cash, t.amount_minor))
        refs.append(ref)
    if sum(t.amount_minor for t in inputs) > MAX_AMOUNT_MINOR:
        raise ValidationFailed("The tenders add up to too much", code="amount_invalid")
    return inputs, refs, cfg.cash_rounding_minor


def complete_basket(
    ctx: Ctx, *, basket_id: UUID, idempotency_key: UUID, tenders: list[TenderBody]
) -> tuple[Sale, bool]:
    # A late retry must get the stored sale even after the shift closed or changed hands, so
    # look before taking any lock (no shift needed). The locked re-check below stays.
    early = _by_key(ctx, idempotency_key)
    if early is not None and (early.basket_id != basket_id or early.store_id != ctx.store_id):
        raise Conflict(
            "This idempotency key was used for another sale", code="idempotency_conflict"
        )
    if early is not None and early.till_id == ctx.till_id:
        return early, False
    shift, basket = basket_service._begin(ctx)
    existing = _by_key(ctx, idempotency_key)
    if existing is not None:
        return _replay_or_conflict(ctx, existing, basket_id)
    if basket is None or basket.id != basket_id:
        raise Conflict("The till's open basket is not that basket", code="basket_changed")

    lines = basket_service.live_lines(basket_service.lines_of(ctx.session, basket.id))
    if not lines:
        raise ValidationFailed("The basket is empty", code="basket_empty")
    totals = basket_service.basket_totals(ctx, lines)
    inputs, refs, increment = _resolve_tenders(ctx, tenders)
    try:
        settlement = rules.settle(totals.total_minor, inputs, increment)
    except rules.TenderError as exc:
        raise ValidationFailed("The tenders do not settle the sale", code=exc.code) from exc

    try:
        with ctx.session.begin_nested():
            sale = _write(
                ctx, shift, basket, lines, totals, settlement, inputs, refs, idempotency_key
            )
    except IntegrityError as exc:
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != KEY_CONSTRAINT:
            raise
        # Another till raced us with the same key and committed first.
        found = _by_key(ctx, idempotency_key)
        if found is None:
            raise
        return _replay_or_conflict(ctx, found, basket_id)
    return sale, True


def _write(
    ctx: Ctx,
    shift: Shift,
    basket: Basket,
    lines: list,
    totals: rules.Totals,
    settlement: rules.Settlement,
    inputs: list[rules.TenderIn],
    refs: list[str | None],
    key: UUID,
) -> Sale:
    session = ctx.session
    store = basket_service._store(ctx)
    mode = basket_service.rounding_mode(ctx)
    till = session.get(Till, shift.till_id)
    assert till is not None
    now = ctx.clock.now()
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

    sale_lines: list[SaleLine] = []
    for ln in lines:
        tax = rules.line_tax(
            amount_minor=ln.amount_minor,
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
                amount_minor=ln.amount_minor,
                discount_minor=max(0, basket_service.original_amount(ln, mode) - ln.amount_minor),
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
        receipt_code=f"{till.code}-{number:06d}",
        receipt_number=number,
        business_day=rules.business_day(now, store.timezone, store.business_day_cutoff),
        occurred_at=now,
        recorded_at=now,
        cashier_id=basket_service._user(ctx),
        amount_minor=totals.amount_minor,
        tax_minor=totals.tax_minor,
        total_minor=totals.total_minor,
        discount_minor=sum(sl.discount_minor for sl in sale_lines),
        cash_rounding_minor=settlement.rounding_minor,
        cash_tendered_minor=settlement.cash_tendered_minor,
        change_minor=settlement.change_minor,
    )
    session.add(sale)
    session.flush()  # a key collision surfaces here, before any stock or counter change
    for sl in sale_lines:
        sl.sale_id = sale.id
        session.add(sl)
    paid_cash = False
    for t, ref in zip(inputs, refs, strict=True):
        if t.is_cash:
            continue
        session.add(
            SalePayment(
                sale_id=sale.id,
                method=t.method,
                is_cash=False,
                amount_minor=t.amount_minor,
                reference=ref,
            )
        )
    if any(t.is_cash for t in inputs):
        paid_cash = True
        session.add(
            SalePayment(
                sale_id=sale.id,
                method="cash",
                is_cash=True,
                amount_minor=settlement.cash_applied_minor,
            )
        )
    session.flush()
    # Sorted product order (then position): two tills selling the same products in opposite
    # orders must take the product and balance locks in the same order, or they deadlock.
    # One movement per line is kept, so each sale line maps to its own SOLD row.
    for ln in sorted(lines, key=lambda x: (x.product_id, x.position)):
        record_movement(
            ctx,
            product_id=ln.product_id,
            movement_type=MovementType.SOLD,
            quantity_delta=-ln.quantity,
            reason=None,
            reference=("sale", sale.id),
        )
    if paid_cash and settlement.cash_applied_minor > 0:
        add_drawer_entry(
            ctx,
            shift,
            kind="sale",
            amount_minor=settlement.cash_applied_minor,
            reference=("sale", sale.id),
        )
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
            "total_minor": sale.total_minor,
            "tax_minor": sale.tax_minor,
            "discount_minor": sale.discount_minor,
            "cash_rounding_minor": sale.cash_rounding_minor,
            "cash_tendered_minor": sale.cash_tendered_minor,
            "change_minor": sale.change_minor,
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
