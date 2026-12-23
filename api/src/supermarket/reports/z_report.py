"""The Z report: end-of-day reconciliation for one till or the whole store.

Read-only. Everything is aggregated in SQL with GROUP BY. Sign conventions:

* Tender, sale, tax and refund figures are positive amounts; `tenders.net_minor` is
  sales minus refunds.
* The `cash` section reports drawer entries the way the drawer ledger stores them: money
  into the drawer is positive (floats, sales, paid_in), money out is negative (refunds,
  paid_out, pickups). `expected_minor` is their sum across the shifts.
* Cash and shifts are selected by `shifts.business_day`; sales, returns and tenders by their
  own `business_day`. A shift that is still selling after the cut-off puts those later cash
  sales into the shift's day for `cash`, but into the next day for `sales` and `tenders`.
  Each shift row carries `spans_cutoff` (closed_at, or now if open, is at or after the end of
  its business day) and `shifts_spanning_cutoff` counts them, so the two sections can be
  reconciled by hand.
* `manual` (manual sales, which belong to no till) is only filled in for a store report;
  a till report returns zero for both fields.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from supermarket.audit.models import AuditLog
from supermarket.auth.models import User
from supermarket.checkout import rules
from supermarket.checkout.basket_models import Basket, BasketLine
from supermarket.checkout.sale_models import Sale, SaleDiscount, SaleLine, SalePayment
from supermarket.checkout.tills_models import Till
from supermarket.core.errors import NotFound
from supermarket.customers.models import LoyaltyEntry
from supermarket.returns.models import Return, ReturnLine
from supermarket.shifts.models import DrawerEntry, Shift
from supermarket.stored_value.models import StoredValueAccount, StoredValueEntry
from supermarket.stores.models import Store


class ZTillRef(BaseModel):
    id: UUID
    code: str


class SalesSection(BaseModel):
    """`total_minor` is what the sales took: goods (`goods_total_minor`) and gift card loads
    (`card_loads_minor`). Amount, tax and the tax bands are of the goods only."""

    count: int
    amount_minor: int
    tax_minor: int
    total_minor: int
    goods_total_minor: int
    card_loads_minor: int
    discount_minor: int
    cash_rounding_minor: int


class TaxBandOut(BaseModel):
    rate_bp: int
    amount_minor: int
    tax_minor: int


class TenderOut(BaseModel):
    method: str
    sales_minor: int
    refunds_minor: int
    net_minor: int


class RefundsSection(BaseModel):
    count: int
    with_receipt_minor: int
    without_receipt_minor: int
    total_minor: int
    # Σ returns.cash_rounding_minor (payout − refund): makes the Z identity visible
    cash_rounding_minor: int


class VoidsSection(BaseModel):
    lines_count: int
    lines_minor: int
    baskets_count: int
    baskets_minor: int


class DrawerSection(BaseModel):
    """Drawer openings that moved no money: no-sales and till receipt reprints (ruling F-2)."""

    no_sales: int
    reprints: int


class CashSection(BaseModel):
    floats_minor: int
    sales_minor: int
    refunds_minor: int
    paid_in_minor: int
    paid_out_minor: int
    pickups_minor: int
    expected_minor: int


class ShiftRow(BaseModel):
    id: UUID
    till_code: str
    cashier: str
    opened_at: datetime
    closed_at: datetime | None
    expected_minor: int | None
    counted_minor: int | None
    variance_minor: int | None
    # the shift ran past the end of its business day (closed_at, or now if open, >= the cut-off)
    spans_cutoff: bool


class PromotionRow(BaseModel):
    """A promotion's discounts on the day's sales (sale_discounts), and how many sales had it.
    `sales.discount_minor` already includes these discounts."""

    promotion_id: UUID
    name: dict[str, str]  # as stored with the sales
    count_sales: int
    discount_minor: int


class LoyaltySection(BaseModel):
    """Points moved by the day's sales (earned, redeemed) and returns (reversed), as positive
    numbers. The money a points tender took is in `tenders` like any other method."""

    points_earned: int
    points_redeemed: int
    points_reversed: int


class RedeemedByKind(BaseModel):
    gift_card: int
    store_credit: int


class StoredValueSection(BaseModel):
    """Money put on and taken off cards by the day's sales and returns, as positive amounts.
    A load is money owed to the customer, not a sale of goods; what cards paid is also in
    `tenders` under their method, like any other tender. A refund to store credit is in
    `refunds` and in `tenders` under its method (`store_credit`); the notes it issued are
    `store_credit_issued_minor`."""

    gift_cards_activated: int
    loads_minor: int  # activations and reloads
    redeemed_by_kind: RedeemedByKind
    refunded_to_cards_minor: int  # refunds back to gift cards the sales were paid with
    store_credit_issued_minor: int


class ManualSection(BaseModel):
    count: int
    total_minor: int


class ZReport(BaseModel):
    business_day: date
    till: ZTillRef | None
    sales: SalesSection
    tax_bands: list[TaxBandOut]
    tenders: list[TenderOut]
    refunds: RefundsSection
    voids: VoidsSection
    drawer: DrawerSection
    cash: CashSection
    shifts: list[ShiftRow]
    variance_minor: int
    open_shifts: int
    shifts_spanning_cutoff: int
    manual: ManualSection
    promotions: list[PromotionRow]  # by discount_minor descending, then promotion_id
    loyalty: LoyaltySection
    stored_value: StoredValueSection


def _sum(column):  # noqa: ANN001, ANN202
    return func.coalesce(func.sum(column), 0)


def z_report(
    session: Session,
    store_id: UUID,
    business_day: date,
    till_id: UUID | None,
    *,
    now: datetime | None = None,
) -> ZReport:
    store = session.get(Store, store_id)
    if store is None:
        raise NotFound("Store not found")
    till: Till | None = None
    if till_id is not None:
        till = session.scalar(select(Till).where(Till.id == till_id, Till.store_id == store_id))
        if till is None:
            raise NotFound("Till not found", code="till_not_found")

    def scoped(model, *extra):  # noqa: ANN001, ANN202
        conds = [model.store_id == store_id, model.business_day == business_day, *extra]
        if till_id is not None:
            conds.append(model.till_id == till_id)
        return conds

    # ---- sales ------------------------------------------------------------------------
    s = session.execute(
        select(
            func.count(Sale.id),
            _sum(Sale.amount_minor),
            _sum(Sale.tax_minor),
            _sum(Sale.total_minor),
            _sum(Sale.discount_minor),
            _sum(Sale.cash_rounding_minor),
            _sum(Sale.card_loads_minor),
        ).where(*scoped(Sale))
    ).one()
    sales = SalesSection(
        count=s[0],
        amount_minor=int(s[1]),
        tax_minor=int(s[2]),
        total_minor=int(s[3]),
        goods_total_minor=int(s[3]) - int(s[6]),
        card_loads_minor=int(s[6]),
        discount_minor=int(s[4]),
        cash_rounding_minor=int(s[5]),
    )
    manual = ManualSection(count=0, total_minor=0)
    if till_id is None:
        m = session.execute(
            select(func.count(Sale.id), _sum(Sale.total_minor)).where(
                *scoped(Sale, Sale.is_manual.is_(True))
            )
        ).one()
        manual = ManualSection(count=m[0], total_minor=int(m[1]))

    # ---- promotions -------------------------------------------------------------------
    promo_rows = session.execute(
        select(
            SaleDiscount.promotion_id,
            func.count(func.distinct(SaleDiscount.sale_id)),
            _sum(SaleDiscount.discount_minor),
        )
        .join(Sale, Sale.id == SaleDiscount.sale_id)
        .where(*scoped(Sale))
        .group_by(SaleDiscount.promotion_id)
    ).all()
    # the name stored with the promotion's latest sale of the day
    names = dict(
        session.execute(
            select(SaleDiscount.promotion_id, SaleDiscount.name)
            .ext(distinct_on(SaleDiscount.promotion_id))
            .join(Sale, Sale.id == SaleDiscount.sale_id)
            .where(*scoped(Sale))
            .order_by(SaleDiscount.promotion_id, SaleDiscount.id.desc())
        ).all()
    )
    promotions = sorted(
        (
            PromotionRow(
                promotion_id=pid,
                name=names[pid],
                count_sales=count,
                discount_minor=int(total),
            )
            for pid, count, total in promo_rows
        ),
        key=lambda row: (-row.discount_minor, row.promotion_id),
    )

    # ---- loyalty ----------------------------------------------------------------------
    by_sale = dict(
        session.execute(
            select(LoyaltyEntry.kind, _sum(func.abs(LoyaltyEntry.points)))
            .join(Sale, Sale.id == LoyaltyEntry.sale_id)
            .where(*scoped(Sale))
            .group_by(LoyaltyEntry.kind)
        ).all()
    )
    reversed_points = session.scalar(
        select(_sum(func.abs(LoyaltyEntry.points)))
        .join(Return, Return.id == LoyaltyEntry.return_id)
        .where(*scoped(Return), LoyaltyEntry.kind == "reversed")
    )
    loyalty = LoyaltySection(
        points_earned=int(by_sale.get("earned", 0)),
        points_redeemed=int(by_sale.get("redeemed", 0)),
        points_reversed=int(reversed_points or 0),
    )

    # ---- stored value -----------------------------------------------------------------
    is_gift = StoredValueAccount.kind == "gift_card"
    redeemed = StoredValueEntry.kind == "redeemed"
    taken = -StoredValueEntry.amount_minor
    sv = session.execute(
        select(
            _sum(case((is_gift & (StoredValueEntry.kind == "issued"), 1), else_=0)),
            _sum(
                case(
                    (
                        is_gift & StoredValueEntry.kind.in_(("issued", "loaded")),
                        StoredValueEntry.amount_minor,
                    ),
                    else_=0,
                )
            ),
            _sum(case((is_gift & redeemed, taken), else_=0)),
            _sum(case((~is_gift & redeemed, taken), else_=0)),
        )
        .join(Sale, Sale.id == StoredValueEntry.sale_id)
        .join(StoredValueAccount, StoredValueAccount.id == StoredValueEntry.account_id)
        .where(*scoped(Sale))
    ).one()
    by_return = session.execute(
        select(
            _sum(
                case((StoredValueEntry.kind == "refunded", StoredValueEntry.amount_minor), else_=0)
            ),
            _sum(
                case(
                    (
                        (StoredValueEntry.kind == "issued") & ~is_gift,
                        StoredValueEntry.amount_minor,
                    ),
                    else_=0,
                )
            ),
        )
        .join(Return, Return.id == StoredValueEntry.return_id)
        .join(StoredValueAccount, StoredValueAccount.id == StoredValueEntry.account_id)
        .where(*scoped(Return))
    ).one()
    stored_value = StoredValueSection(
        gift_cards_activated=int(sv[0]),
        loads_minor=int(sv[1]),
        redeemed_by_kind=RedeemedByKind(gift_card=int(sv[2]), store_credit=int(sv[3])),
        refunded_to_cards_minor=int(by_return[0]),
        store_credit_issued_minor=int(by_return[1]),
    )

    # ---- refunds ----------------------------------------------------------------------
    r = session.execute(
        select(
            func.count(Return.id),
            _sum(case((Return.sale_id.is_not(None), Return.refund_minor), else_=0)),
            _sum(case((Return.sale_id.is_(None), Return.refund_minor), else_=0)),
            _sum(Return.refund_minor),
            _sum(Return.cash_rounding_minor),
        ).where(*scoped(Return))
    ).one()
    refunds = RefundsSection(
        count=r[0],
        with_receipt_minor=int(r[1]),
        without_receipt_minor=int(r[2]),
        total_minor=int(r[3]),
        cash_rounding_minor=int(r[4]),
    )

    # ---- tenders ----------------------------------------------------------------------
    paid = dict(
        session.execute(
            select(SalePayment.method, _sum(SalePayment.amount_minor))
            .join(Sale, Sale.id == SalePayment.sale_id)
            .where(*scoped(Sale))
            .group_by(SalePayment.method)
        ).all()
    )
    # cash refunds are what left the drawer: the refund plus its rounding
    paid_back = dict(
        session.execute(
            select(
                Return.method,
                _sum(
                    Return.refund_minor
                    + case((Return.is_cash.is_(True), Return.cash_rounding_minor), else_=0)
                ),
            )
            .where(*scoped(Return))
            .group_by(Return.method)
        ).all()
    )
    tenders = [
        TenderOut(
            method=method,
            sales_minor=int(paid.get(method, 0)),
            refunds_minor=int(paid_back.get(method, 0)),
            net_minor=int(paid.get(method, 0)) - int(paid_back.get(method, 0)),
        )
        for method in sorted(set(paid) | set(paid_back))
    ]

    # ---- tax bands, net of refunds ------------------------------------------------------
    bands: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for rate, amount, tax in session.execute(
        select(SaleLine.tax_rate_bp, _sum(SaleLine.amount_minor), _sum(SaleLine.tax_minor))
        .join(Sale, Sale.id == SaleLine.sale_id)
        .where(*scoped(Sale))
        .group_by(SaleLine.tax_rate_bp)
    ):
        bands[rate][0] += int(amount)
        bands[rate][1] += int(tax)
    for rate, refund_total, tax in session.execute(
        select(ReturnLine.tax_rate_bp, _sum(ReturnLine.refund_minor), _sum(ReturnLine.tax_minor))
        .join(Return, Return.id == ReturnLine.return_id)
        .where(*scoped(Return))
        .group_by(ReturnLine.tax_rate_bp)
    ):
        # a tax-exclusive refund includes its tax; the band amount is what excludes it
        amount = int(refund_total) - (0 if store.prices_include_tax else int(tax))
        bands[rate][0] -= amount
        bands[rate][1] -= int(tax)
    tax_bands = [
        TaxBandOut(rate_bp=k, amount_minor=v[0], tax_minor=v[1]) for k, v in sorted(bands.items())
    ]

    # ---- voids: by timestamp, the business day's UTC range ----------------------------------
    tz, cutoff = store.timezone, store.business_day_cutoff
    start = rules.business_day_end(business_day - timedelta(days=1), tz, cutoff)
    end = rules.business_day_end(business_day, tz, cutoff)
    line_conds = [
        Basket.store_id == store_id,
        BasketLine.voided_at >= start,
        BasketLine.voided_at < end,
        BasketLine.voided_with_basket.is_(False),
    ]
    if till_id is not None:
        line_conds.append(BasketLine.voided_till_id == till_id)
    vl = session.execute(
        select(func.count(BasketLine.id), _sum(BasketLine.amount_minor))
        .join(Basket, Basket.id == BasketLine.basket_id)
        .where(*line_conds)
    ).one()
    basket_conds = [
        Basket.store_id == store_id,
        Basket.status == "voided",
        Basket.closed_at >= start,
        Basket.closed_at < end,
    ]
    if till_id is not None:
        basket_conds.append(Basket.till_id == till_id)
    baskets_count = session.scalar(select(func.count(Basket.id)).where(*basket_conds)) or 0
    baskets_minor = session.scalar(
        select(_sum(BasketLine.amount_minor))
        .join(Basket, Basket.id == BasketLine.basket_id)
        .where(*basket_conds, BasketLine.voided_with_basket.is_(True))
    )
    voids = VoidsSection(
        lines_count=vl[0],
        lines_minor=int(vl[1]),
        baskets_count=baskets_count,
        baskets_minor=int(baskets_minor or 0),
    )

    # ---- drawer openings without money: from the audit log, by timestamp like voids ------
    drawer_conds = [
        AuditLog.store_id == store_id,
        AuditLog.occurred_at >= start,
        AuditLog.occurred_at < end,
        AuditLog.action.in_(("drawer.no_sale", "drawer.no_sale_replay", "receipt.reprint")),
        AuditLog.till_id.is_not(None),
    ]
    if till_id is not None:
        drawer_conds.append(AuditLog.till_id == till_id)
    openings = dict(
        session.execute(
            select(AuditLog.action, func.count(AuditLog.id))
            .where(*drawer_conds)
            .group_by(AuditLog.action)
        ).all()
    )
    drawer = DrawerSection(
        # a replayed no-sale slip opens the drawer again: it counts as an opening
        no_sales=int(openings.get("drawer.no_sale", 0))
        + int(openings.get("drawer.no_sale_replay", 0)),
        reprints=int(openings.get("receipt.reprint", 0)),
    )

    # ---- cash and shifts ----------------------------------------------------------------
    shift_conds = [Shift.store_id == store_id, Shift.business_day == business_day]
    if till_id is not None:
        shift_conds.append(Shift.till_id == till_id)
    by_kind = dict(
        session.execute(
            select(DrawerEntry.kind, _sum(DrawerEntry.amount_minor))
            .join(Shift, Shift.id == DrawerEntry.shift_id)
            .where(*shift_conds)
            .group_by(DrawerEntry.kind)
        ).all()
    )
    now = now or datetime.now(UTC)
    day_end = end  # business_day_end(business_day), computed for the voids above
    spanning = 0
    shifts: list[ShiftRow] = []
    expected_total = variance_total = open_shifts = 0
    rows = session.execute(
        select(Shift, Till.code, User.display_name, _sum(DrawerEntry.amount_minor))
        .join(Till, Till.id == Shift.till_id)
        .join(User, User.id == Shift.user_id)
        .outerjoin(DrawerEntry, DrawerEntry.shift_id == Shift.id)
        .where(*shift_conds)
        .group_by(Shift.id, Till.code, User.display_name)
        .order_by(Shift.opened_at, Shift.id)
    ).all()
    for shift, till_code, cashier, ledger in rows:
        closed = shift.closed_at is not None
        # an open shift's expected cash is the drawer ledger so far (as shifts.expected_cash)
        expected_total += shift.expected_minor if closed else int(ledger)
        if closed:
            variance_total += shift.variance_minor or 0
        else:
            open_shifts += 1
        spans = (shift.closed_at or now) >= day_end
        spanning += spans
        shifts.append(
            ShiftRow(
                id=shift.id,
                till_code=till_code,
                cashier=cashier,
                opened_at=shift.opened_at,
                closed_at=shift.closed_at,
                expected_minor=shift.expected_minor if closed else None,
                counted_minor=shift.counted_minor if closed else None,
                variance_minor=shift.variance_minor if closed else None,
                spans_cutoff=spans,
            )
        )
    cash = CashSection(
        floats_minor=int(by_kind.get("float", 0)),
        sales_minor=int(by_kind.get("sale", 0)),
        refunds_minor=int(by_kind.get("refund", 0)),
        paid_in_minor=int(by_kind.get("paid_in", 0)),
        paid_out_minor=int(by_kind.get("paid_out", 0)),
        pickups_minor=int(by_kind.get("pickup", 0)),
        expected_minor=expected_total,
    )
    return ZReport(
        business_day=business_day,
        till=ZTillRef(id=till.id, code=till.code) if till else None,
        sales=sales,
        tax_bands=tax_bands,
        tenders=tenders,
        refunds=refunds,
        voids=voids,
        drawer=drawer,
        cash=cash,
        shifts=shifts,
        variance_minor=variance_total,
        open_shifts=open_shifts,
        shifts_spanning_cutoff=spanning,
        manual=manual,
        promotions=promotions,
        loyalty=loyalty,
        stored_value=stored_value,
    )
