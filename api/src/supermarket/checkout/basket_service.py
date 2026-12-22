"""Server-side baskets: scanning, line changes, suspend and resume.

Every mutation takes locks in one order (ruling L1): `authorize` first (it uses its own
session), then the till's shift row, then the basket row(s) FOR UPDATE in sorted id order.
Holding the shift lock serialises all of a till's work, so `close_shift` sees its baskets
consistently. A line's price is fixed when it is added; totals always come from stored line
values, never from current prices.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.audit import service as audit
from supermarket.auth.permissions import Permission
from supermarket.catalogue.barcodes import InvalidBarcode, normalise_barcode
from supermarket.catalogue.models import Barcode, Product
from supermarket.checkout import rules
from supermarket.checkout.approval import ApprovalIn, authorize
from supermarket.checkout.basket_models import Basket, BasketLine
from supermarket.checkout.free_text import refuse_card_text
from supermarket.checkout.scale import ScaleRead, parse_layouts, read_scale_barcode
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.core.context import Ctx
from supermarket.core.errors import Conflict, NotFound, ValidationFailed
from supermarket.core.money import MAX_AMOUNT_MINOR
from supermarket.pricing.service import current_prices
from supermarket.pricing.tax_service import current_rate_bp
from supermarket.shifts.models import Shift
from supermarket.shifts.service import require_own_shift
from supermarket.stores.models import Store

MAX_EACH = 9_999
MAX_WEIGHT_G = 100_000
REASON_MAX = 200


# ---- small helpers ----------------------------------------------------------------------


def _till(ctx: Ctx) -> UUID:
    assert ctx.till_id is not None  # require_till / require_own_shift guarantee it
    return ctx.till_id


def _user(ctx: Ctx) -> UUID:
    assert ctx.actor.user_id is not None
    return ctx.actor.user_id


def _store(ctx: Ctx) -> Store:
    store = ctx.session.get(Store, ctx.store_id)
    if store is None:
        raise NotFound("Store not found")
    return store


def rounding_mode(ctx: Ctx) -> rules.Rounding:
    assert ctx.store_id is not None
    return rules.Rounding(get_checkout_settings(ctx.session, ctx.store_id).tax_rounding)


def _unknown(code: str) -> NotFound:
    return NotFound("No product has this barcode", code="unknown_barcode", details={"code": code})


def _quantity_ok(unit_type: str, quantity: int | None) -> int:
    top = MAX_EACH if unit_type == "each" else MAX_WEIGHT_G
    if quantity is None or isinstance(quantity, bool) or not 1 <= quantity <= top:
        raise ValidationFailed(
            f"Quantity must be 1 to {top}", code="quantity_invalid", details={"max": top}
        )
    return quantity


def _amount_ok(amount: int) -> int:
    if not 0 <= amount <= MAX_AMOUNT_MINOR:
        raise ValidationFailed("Amount out of range", code="amount_invalid")
    return amount


def _reason(text: str | None, *, required: bool) -> str | None:
    cleaned = (text or "").strip()
    if not cleaned:
        if required:
            raise ValidationFailed("A reason is required", code="reason_invalid")
        return None
    if len(cleaned) > REASON_MAX:
        raise ValidationFailed("The reason is too long", code="reason_invalid")
    refuse_card_text(cleaned)
    return cleaned


def lines_of(session: Session, basket_id: UUID) -> list[BasketLine]:
    return list(
        session.scalars(
            select(BasketLine)
            .where(BasketLine.basket_id == basket_id)
            .order_by(BasketLine.position)
            .execution_options(populate_existing=True)
        )
    )


def live_lines(lines: list[BasketLine]) -> list[BasketLine]:
    return [ln for ln in lines if ln.voided_at is None]


def basket_totals(ctx: Ctx, lines: list[BasketLine]) -> rules.Totals:
    """Totals of the live lines, with tax recomputed from each line's stored rate."""
    return rules.basket_totals(
        [rules.TaxedLine(ln.amount_minor, ln.tax_rate_bp) for ln in live_lines(lines)],
        prices_include_tax=_store(ctx).prices_include_tax,
        mode=rounding_mode(ctx),
    )


def original_amount(line: BasketLine, mode: rules.Rounding) -> int:
    """What the line would cost at its original price (a label-priced line has no discount)."""
    if line.price_source == "label":
        return line.amount_minor
    return rules.line_amount(
        unit_type=line.unit_type,  # type: ignore[arg-type]
        quantity=line.quantity,
        unit_price_minor=line.original_price_minor,
        mode=mode,
    )


def _open_basket(session: Session, till_id: UUID, *, lock: bool) -> Basket | None:
    stmt = select(Basket).where(Basket.till_id == till_id, Basket.status == "open")
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return session.execute(stmt).scalar_one_or_none()


def _begin(ctx: Ctx) -> tuple[Shift, Basket | None]:
    """Shift lock, then this till's open basket lock (None if there is none)."""
    shift = require_own_shift(ctx, lock=True)
    basket = _open_basket(ctx.session, _till(ctx), lock=True)
    if basket is not None:
        basket.shift_id = shift.id  # a basket carried over a shift change follows the till
    return shift, basket


def _need_basket(basket: Basket | None) -> Basket:
    if basket is None:
        raise NotFound("There is no open basket")
    return basket


def _new_basket(ctx: Ctx, shift: Shift) -> Basket:
    basket = Basket(
        store_id=shift.store_id,
        till_id=shift.till_id,
        shift_id=shift.id,
        status="open",
        created_by=_user(ctx),
        created_at=ctx.clock.now(),
    )
    ctx.session.add(basket)
    ctx.session.flush()
    return basket


def _snapshot(basket: Basket, lines: list[BasketLine], ctx: Ctx) -> dict:
    totals = basket_totals(ctx, lines)
    return {
        "status": basket.status,
        "lines": len(live_lines(lines)),
        "total_minor": totals.total_minor,
    }


def _line_snapshot(line: BasketLine) -> dict:
    return {
        "line_id": str(line.id),
        "sku": line.sku,
        "quantity": line.quantity,
        "unit_price_minor": line.unit_price_minor,
        "original_price_minor": line.original_price_minor,
        "amount_minor": line.amount_minor,
        "price_source": line.price_source,
    }


# ---- adding lines -----------------------------------------------------------------------


def _line_for_edit(ctx: Ctx, basket: Basket, line_id: UUID) -> BasketLine:
    line = ctx.session.execute(
        select(BasketLine)
        .where(BasketLine.id == line_id, BasketLine.basket_id == basket.id)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if line is None:
        raise NotFound("Line not found")
    if line.voided_at is not None:
        raise Conflict("The line is voided", code="line_voided")
    return line


def _add_line(
    ctx: Ctx,
    basket: Basket,
    product: Product,
    *,
    quantity: int,
    unit_price_minor: int,
    original_price_minor: int,
    price_source: str,
    amount_minor: int,
    barcode: str | None,
) -> None:
    session = ctx.session
    now = ctx.clock.now()
    lines = lines_of(session, basket.id)
    rate = current_rate_bp(session, product.tax_class_id, now)
    if rate is None:
        raise Conflict(
            "The product has no tax rate",
            code="no_tax_rate",
            details={"product_id": str(product.id)},
        )
    session.add(
        BasketLine(
            basket_id=basket.id,
            position=max((ln.position for ln in lines), default=0) + 1,
            product_id=product.id,
            sku=product.sku,
            name=dict(product.name),
            unit_type=product.unit_type,
            tax_class_id=product.tax_class_id,
            tax_class_code=product.tax_class.code,
            tax_rate_bp=rate,
            barcode=barcode,
            quantity=quantity,
            unit_price_minor=_amount_ok(unit_price_minor),
            original_price_minor=_amount_ok(original_price_minor),
            price_source=price_source,
            amount_minor=_amount_ok(amount_minor),
            created_at=now,
        )
    )
    session.flush()


def _price_of(ctx: Ctx, product: Product) -> int:
    assert ctx.store_id is not None
    price = current_prices(ctx.session, ctx.store_id, [product.id], ctx.clock.now()).get(product.id)
    if price is None:
        raise Conflict(
            "The product has no price", code="no_price", details={"product_id": str(product.id)}
        )
    return price.amount_minor


def _find_scanned(ctx: Ctx, code: str) -> tuple[Product, ScaleRead | None, str]:
    """The product for a scan, the decoded scale label if it was one, and the stored barcode."""
    assert ctx.store_id is not None
    session = ctx.session
    # A registered barcode always wins: an in-store code that happens to start with a scale
    # layout's prefix must still find the product it was registered to.
    try:
        normalised: str | None = normalise_barcode(code)
    except InvalidBarcode:
        normalised = None
    if normalised is not None:
        product = session.scalar(
            select(Product)
            .join(Barcode, Barcode.product_id == Product.id)
            .where(Barcode.code == normalised)
        )
        if product is not None:
            return product, None, normalised
    layouts = parse_layouts(get_checkout_settings(session, ctx.store_id).scale_layouts)
    try:
        read = read_scale_barcode(code, layouts)
    except InvalidBarcode:
        raise _unknown(code) from None
    if read is not None:
        product = session.scalar(select(Product).where(Product.plu == read.item_code))
        if product is None:
            raise _unknown(code)
        return product, read, code.strip()
    raise _unknown(code)


def _priced_plan(ctx: Ctx, product: Product, quantity: int, barcode: str | None) -> dict:
    price = _price_of(ctx, product)
    amount = rules.line_amount(
        unit_type=product.unit_type,  # type: ignore[arg-type]
        quantity=quantity,
        unit_price_minor=price,
        mode=rounding_mode(ctx),
    )
    return {
        "quantity": quantity,
        "unit_price_minor": price,
        "original_price_minor": price,
        "price_source": "price",
        "amount_minor": amount,
        "barcode": barcode,
    }


def _label_plan(ctx: Ctx, product: Product, label: int, barcode: str) -> dict:
    """A price label: the shopper pays the printed amount, whatever the current price is."""
    label = _amount_ok(label)
    if product.unit_type == "each":
        return {
            "quantity": 1,
            "unit_price_minor": label,
            "original_price_minor": label,
            "price_source": "label",
            "amount_minor": label,
            "barcode": barcode,
        }
    per_kg = _price_of(ctx, product)
    grams = max(1, rules.divide_round(label * 1000, per_kg)) if per_kg > 0 else 1
    return {
        "quantity": _quantity_ok("weight", grams),
        "unit_price_minor": per_kg,
        "original_price_minor": per_kg,
        "price_source": "label",
        "amount_minor": label,
        "barcode": barcode,
    }


def _commit_plan(ctx: Ctx, shift: Shift, basket: Basket | None, product: Product, plan: dict):
    """Create the basket only once the line is known to be valid."""
    if basket is None:
        basket = _new_basket(ctx, shift)
    _add_line(ctx, basket, product, **plan)
    return basket


def scan(ctx: Ctx, code: str) -> Basket:
    shift, basket = _begin(ctx)
    product, read, barcode = _find_scanned(ctx, code)
    pid = {"product_id": str(product.id)}
    if read is None:
        if product.unit_type == "weight":
            raise Conflict("This product must be weighed", code="weight_required", details=pid)
        plan = _priced_plan(ctx, product, 1, barcode)
    elif read.value_kind == "weight_g":
        if product.unit_type != "weight":
            raise Conflict(
                "A weight label on a counted product", code="label_mismatch", details=pid
            )
        plan = _priced_plan(ctx, product, _quantity_ok("weight", read.value), barcode)
    else:
        plan = _label_plan(ctx, product, read.value, barcode)
    return _commit_plan(ctx, shift, basket, product, plan)


def add_product(ctx: Ctx, product_id: UUID, quantity: int | None) -> Basket:
    shift, basket = _begin(ctx)
    product = ctx.session.get(Product, product_id)
    if product is None:
        raise NotFound("Product not found")
    if quantity is None and product.unit_type == "each":
        quantity = 1
    plan = _priced_plan(ctx, product, _quantity_ok(product.unit_type, quantity), None)
    return _commit_plan(ctx, shift, basket, product, plan)


# ---- changing lines ---------------------------------------------------------------------


def current_basket(ctx: Ctx) -> Basket | None:
    require_own_shift(ctx)
    return _open_basket(ctx.session, _till(ctx), lock=False)


def set_quantity(ctx: Ctx, line_id: UUID, quantity: int) -> Basket:
    _, basket = _begin(ctx)
    basket = _need_basket(basket)
    line = _line_for_edit(ctx, basket, line_id)
    if line.price_source == "label":
        raise Conflict("A label-priced line cannot change quantity", code="label_priced")
    new_quantity = _quantity_ok(line.unit_type, quantity)
    if new_quantity < line.quantity:  # taking items off is a void, with its record
        raise Conflict(
            "Lowering a quantity needs a void: void the line and scan again",
            code="void_required",
            details={"line_id": str(line.id)},
        )
    before = _line_snapshot(line)
    line.quantity = new_quantity
    line.amount_minor = _amount_ok(
        rules.line_amount(
            unit_type=line.unit_type,  # type: ignore[arg-type]
            quantity=line.quantity,
            unit_price_minor=line.unit_price_minor,
            mode=rounding_mode(ctx),
        )
    )
    ctx.session.flush()
    audit.record(
        ctx,
        action="basket.set_quantity",
        entity_type="basket",
        entity_id=basket.id,
        before=before,
        after=_line_snapshot(line),
    )
    return basket


def _mark_voided(
    ctx: Ctx,
    shift: Shift,
    line: BasketLine,
    approved_by: UUID | None,
    *,
    with_basket: bool = False,
) -> None:
    """Stamp a line as voided, with the till and shift it happened on (they never move).

    `with_basket` marks a line voided only because its whole basket was (the Z report counts
    those under baskets, not as voided lines).
    """
    line.voided_with_basket = with_basket
    line.voided_at = ctx.clock.now()
    line.voided_by = _user(ctx)
    line.voided_till_id = shift.till_id
    line.voided_shift_id = shift.id
    line.void_approved_by = approved_by


def void_line(ctx: Ctx, line_id: UUID, reason: str | None) -> Basket:
    clean = _reason(reason, required=False)
    shift, basket = _begin(ctx)
    basket = _need_basket(basket)
    line = _line_for_edit(ctx, basket, line_id)
    _mark_voided(ctx, shift, line, None)
    ctx.session.flush()
    audit.record(
        ctx,
        action="basket.void_line",
        entity_type="basket",
        entity_id=basket.id,
        before=_line_snapshot(line),
        reason=clean,
    )
    return basket


def override_price(
    ctx: Ctx, line_id: UUID, *, unit_price_minor: int, reason: str, approval: ApprovalIn | None
) -> Basket:
    _amount_ok(unit_price_minor)
    clean = _reason(reason, required=True)
    # Before any lock of ours: the approval check locks the approver's row in its own session.
    approved_by = authorize(ctx, Permission.TILL_PRICE_OVERRIDE, approval)
    _, basket = _begin(ctx)
    basket = _need_basket(basket)
    line = _line_for_edit(ctx, basket, line_id)
    if line.price_source == "label":
        raise Conflict("A label-priced line cannot be overridden", code="label_priced")
    assert ctx.store_id is not None
    max_bp = get_checkout_settings(ctx.session, ctx.store_id).price_override_max_bp
    original = line.original_price_minor
    if (original - unit_price_minor) * 10_000 > max_bp * original:  # cuts past the limit
        raise Conflict(
            "The reduction is over the limit",
            code="override_over_limit",
            details={"max_bp": max_bp},
        )
    before = _line_snapshot(line)
    line.unit_price_minor = unit_price_minor
    line.price_source = "override"
    line.amount_minor = _amount_ok(
        rules.line_amount(
            unit_type=line.unit_type,  # type: ignore[arg-type]
            quantity=line.quantity,
            unit_price_minor=unit_price_minor,
            mode=rounding_mode(ctx),
        )
    )
    line.override_by = _user(ctx)
    line.override_approved_by = approved_by
    line.override_reason = clean
    ctx.session.flush()
    audit.record(
        ctx,
        action="basket.price_override",
        entity_type="basket",
        entity_id=basket.id,
        before=before,
        after=_line_snapshot(line),
        reason=clean,
        approved_by=approved_by,
    )
    return basket


# ---- the basket as a whole --------------------------------------------------------------


def void_basket(ctx: Ctx, reason: str, approval: ApprovalIn | None) -> None:
    clean = _reason(reason, required=True)
    approved_by = authorize(ctx, Permission.TILL_VOID_BASKET, approval)
    shift, basket = _begin(ctx)
    basket = _need_basket(basket)
    lines = lines_of(ctx.session, basket.id)
    before = _snapshot(basket, lines, ctx)
    for line in live_lines(lines):
        _mark_voided(ctx, shift, line, approved_by, with_basket=True)
    basket.status = "voided"
    basket.closed_at = ctx.clock.now()
    ctx.session.flush()
    audit.record(
        ctx,
        action="basket.void",
        entity_type="basket",
        entity_id=basket.id,
        before=before,
        after={"status": "voided"},
        reason=clean,
        approved_by=approved_by,
    )


def suspend(ctx: Ctx) -> Basket:
    _, basket = _begin(ctx)
    basket = _need_basket(basket)
    lines = lines_of(ctx.session, basket.id)
    if not live_lines(lines):
        raise Conflict("The basket has nothing in it", code="basket_empty")
    store = _store(ctx)
    now = ctx.clock.now()
    day = rules.business_day(now, store.timezone, store.business_day_cutoff)
    basket.status = "suspended"
    basket.till_id = None
    basket.shift_id = None
    basket.suspended_at = now
    basket.suspended_by = _user(ctx)
    basket.expires_at = rules.business_day_end(day, store.timezone, store.business_day_cutoff)
    ctx.session.flush()
    audit.record(
        ctx,
        action="basket.suspend",
        entity_type="basket",
        entity_id=basket.id,
        after=_snapshot(basket, lines, ctx) | {"expires_at": basket.expires_at.isoformat()},
    )
    return basket


def list_suspended(ctx: Ctx) -> list[Basket]:
    require_own_shift(ctx)
    return list(
        ctx.session.scalars(
            select(Basket)
            .where(
                Basket.store_id == ctx.store_id,
                Basket.status == "suspended",
                Basket.expires_at > ctx.clock.now(),
            )
            .order_by(Basket.suspended_at.desc(), Basket.id.desc())
        )
    )


def resume(ctx: Ctx, basket_id: UUID) -> Basket:
    session = ctx.session
    shift = require_own_shift(ctx, lock=True)
    # Our own open basket cannot change under us: everything of this till holds the shift lock.
    mine = _open_basket(session, _till(ctx), lock=False)
    ids = sorted({basket_id} | ({mine.id} if mine else set()))
    locked = {
        b.id: b
        for b in session.scalars(
            select(Basket)
            .where(Basket.id.in_(ids))
            .order_by(Basket.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    target = locked.get(basket_id)
    if target is None or target.store_id != ctx.store_id:
        raise NotFound("Basket not found")
    if target.status != "suspended":
        raise Conflict("The basket is no longer suspended", code="basket_taken")
    now = ctx.clock.now()
    if target.expires_at is not None and target.expires_at <= now:
        raise Conflict("The suspended basket has expired", code="basket_expired")
    if mine is not None:
        current = locked[mine.id]
        if current.status == "open":
            if live_lines(lines_of(session, current.id)):
                raise Conflict("This till has a basket open", code="basket_open")
            # an empty basket is just dropped: 'abandoned', so the Z report sees no void (M1)
            current.status = "abandoned"
            current.closed_at = now
            session.flush()
    target.status = "open"
    target.till_id = shift.till_id
    target.shift_id = shift.id
    target.expires_at = None
    target.suspended_at = None
    target.suspended_by = None
    session.flush()
    audit.record(
        ctx,
        action="basket.resume",
        entity_type="basket",
        entity_id=target.id,
        after=_snapshot(target, lines_of(session, target.id), ctx),
    )
    return target
