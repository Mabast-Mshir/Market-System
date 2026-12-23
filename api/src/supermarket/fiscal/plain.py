"""The plain (non-fiscal) receipt: a document the browser prints on a thermal printer."""

from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from supermarket.auth.models import User
from supermarket.catalogue.models import Product
from supermarket.checkout.sale_models import Sale, SaleDiscount, SaleLine, SalePayment
from supermarket.checkout.settings_service import get_checkout_settings
from supermarket.checkout.tills_models import Till
from supermarket.core.context import Ctx
from supermarket.core.errors import NotFound
from supermarket.customers.models import LoyaltyEntry
from supermarket.fiscal.document import (
    LinePromotion,
    ReceiptCardLoad,
    ReceiptDoc,
    ReceiptLine,
    ReceiptLoyalty,
    ReceiptPayment,
    ReceiptPromotion,
    ReceiptStoreCredit,
    TaxBand,
)
from supermarket.returns.models import Return, ReturnLine
from supermarket.stored_value.models import StoredValueAccount, StoredValueEntry
from supermarket.stored_value.service import mask_code
from supermarket.stores.models import Store


def _header(session: Session, store: Store) -> dict[str, Any]:
    header = dict(get_checkout_settings(session, store.id).receipt_header or {})
    if not header.get("legal_name"):
        header["legal_name"] = store.name
    return header


def _label(tenders: list[dict[str, Any]], code: str, locale: str) -> str:
    for tender in tenders:
        if tender.get("code") == code:
            labels = tender.get("label") or {}
            return labels.get(locale) or labels.get("en") or next(iter(labels.values()), code)
    return code


def _localised(names: dict[str, Any], locale: str, default_locale: str) -> str:
    """The receipt locale's name, else the store default locale's, else any."""
    return names.get(locale) or names.get(default_locale) or next(iter(names.values()), "")


def _promotions(
    session: Session, sale_id: UUID, locale: str, default_locale: str
) -> tuple[dict[UUID, list[LinePromotion]], list[ReceiptPromotion]]:
    """Per sale line, and for the whole sale, the promotions in the order they were applied
    (sale_discounts rows are written in that order, and their ids are time-ordered)."""
    per_line: dict[UUID, list[LinePromotion]] = {}
    totals: dict[UUID, ReceiptPromotion] = {}
    for row in session.scalars(
        select(SaleDiscount).where(SaleDiscount.sale_id == sale_id).order_by(SaleDiscount.id)
    ):
        name = _localised(row.name, locale, default_locale)
        if row.sale_line_id is not None:
            per_line.setdefault(row.sale_line_id, []).append(
                LinePromotion(name, row.discount_minor)
            )
        whole = totals.setdefault(row.promotion_id, ReceiptPromotion(name, 0))
        whole.saving_minor += row.discount_minor
    return per_line, list(totals.values())


def _loyalty(session: Session, sale_id: UUID) -> ReceiptLoyalty | None:
    """From the sale's own entries, so a reprint shows what the sale did, not today."""
    entries = session.scalars(
        select(LoyaltyEntry).where(LoyaltyEntry.sale_id == sale_id).order_by(LoyaltyEntry.id)
    ).all()
    if not entries:
        return None
    return ReceiptLoyalty(
        points_earned=sum(e.points for e in entries if e.kind == "earned"),
        points_redeemed=-sum(e.points for e in entries if e.kind == "redeemed"),
        balance=entries[-1].balance_after,
    )


def _card_entries(
    session: Session, *, sale_id: UUID | None = None, return_id: UUID | None = None
) -> list[tuple[StoredValueEntry, str]]:
    """The stored-value entries a sale or return wrote, with each card's code, in order: a
    reprint shows the balances as they were then, not today."""
    cond = (
        StoredValueEntry.sale_id == sale_id
        if sale_id is not None
        else StoredValueEntry.return_id == return_id
    )
    return [
        (entry, code)
        for entry, code in session.execute(
            select(StoredValueEntry, StoredValueAccount.code)
            .join(StoredValueAccount, StoredValueAccount.id == StoredValueEntry.account_id)
            .where(cond)
            .order_by(StoredValueEntry.id)
        ).all()
    ]


def _local(store: Store, at: datetime) -> str:
    return at.astimezone(ZoneInfo(store.timezone)).isoformat()


def _doc(
    kind: str, store: Store, header: dict[str, Any], *, till_code: str, cashier: str, at: datetime
) -> dict[str, Any]:
    return {
        "kind": kind,
        "header": header,
        "till_code": till_code,
        "cashier": cashier,
        "local_time": _local(store, at),
        "currency_code": store.currency_code,
        "currency_exponent": store.currency_exponent,
        "locale": store.default_locale,
    }


class PlainReceiptModule:
    def sale_receipt(self, session: Session, sale_id: UUID, *, copy: bool) -> ReceiptDoc:
        sale = session.get(Sale, sale_id)
        if sale is None:
            raise NotFound("Sale not found")
        store = session.get(Store, sale.store_id)
        assert store is not None
        till = session.get(Till, sale.till_id) if sale.till_id else None
        cashier = session.get(User, sale.cashier_id)
        lines = session.scalars(
            select(SaleLine).where(SaleLine.sale_id == sale.id).order_by(SaleLine.position)
        ).all()
        pays = session.scalars(
            select(SalePayment).where(SalePayment.sale_id == sale.id).order_by(SalePayment.id)
        ).all()
        tenders = get_checkout_settings(session, store.id).tenders
        bands: dict[int, TaxBand] = {}
        for ln in lines:
            band = bands.setdefault(ln.tax_rate_bp, TaxBand(ln.tax_rate_bp, 0, 0))
            band.amount_minor += ln.amount_minor
            band.tax_minor += ln.tax_minor
        base = _doc(
            "sale",
            store,
            _header(session, store),
            till_code=till.code if till else "",
            cashier=cashier.display_name if cashier else "",
            at=sale.occurred_at,
        )
        per_line, promotions = _promotions(session, sale.id, base["locale"], store.default_locale)
        cards = _card_entries(session, sale_id=sale.id)
        spent = {e.account_id: e.balance_after for e, _ in cards if e.kind == "redeemed"}
        return ReceiptDoc(
            **base,
            receipt_code=sale.receipt_code,
            lines=[
                ReceiptLine(
                    ln.name,
                    ln.sku,
                    ln.quantity,
                    ln.unit_type,
                    ln.unit_price_minor,
                    ln.amount_minor,
                    ln.discount_minor,
                    ln.tax_rate_bp,
                    per_line.get(ln.id, []),
                )
                for ln in lines
            ],
            amount_minor=sale.amount_minor,
            tax_minor=sale.tax_minor,
            total_minor=sale.total_minor,
            bands=sorted(bands.values(), key=lambda b: b.rate_bp),
            payments=[
                ReceiptPayment(
                    p.method,
                    _label(tenders, p.method, store.default_locale),
                    p.amount_minor,
                    p.reference,
                    spent.get(p.stored_value_account_id) if p.stored_value_account_id else None,
                )
                for p in pays
            ],
            cash_tendered_minor=sale.cash_tendered_minor,
            change_minor=sale.change_minor,
            cash_rounding_minor=sale.cash_rounding_minor,
            is_copy=copy,
            is_manual=sale.is_manual,
            barcode=sale.receipt_code,
            cash_due_minor=sum(p.amount_minor for p in pays if p.is_cash),  # the cash applied
            promotions=promotions,
            savings_minor=sum(x.saving_minor for x in promotions),
            loyalty=_loyalty(session, sale.id),
            card_loads=[
                ReceiptCardLoad(mask_code(code), e.amount_minor, e.balance_after)
                for e, code in cards
                if e.kind in ("issued", "loaded")
            ],
        )

    def return_receipt(
        self, session: Session, return_id: UUID, *, copy: bool, reveal_code: bool = False
    ) -> ReceiptDoc:
        """`reveal_code`: print a credit note's code in full (a till's print), else masked."""
        ret = session.get(Return, return_id)
        if ret is None:
            raise NotFound("Return not found")
        store = session.get(Store, ret.store_id)
        assert store is not None
        till = session.get(Till, ret.till_id)
        cashier = session.get(User, ret.created_by)
        rows = session.execute(
            select(ReturnLine, Product, SaleLine)
            .join(Product, Product.id == ReturnLine.product_id)
            .outerjoin(SaleLine, SaleLine.id == ReturnLine.sale_line_id)
            .where(ReturnLine.return_id == ret.id)
            .order_by(ReturnLine.id)
        ).all()
        tenders = get_checkout_settings(session, store.id).tenders
        bands: dict[int, TaxBand] = {}
        # A tax-exclusive store's refund includes tax, so a line's amount is refund - tax,
        # exactly as on the sale receipt (amount + tax = total).
        extra = 0 if store.prices_include_tax else 1

        def amount_of(ln: ReturnLine) -> int:
            return ln.refund_minor - extra * ln.tax_minor

        for ln, _, _ in rows:
            band = bands.setdefault(ln.tax_rate_bp, TaxBand(ln.tax_rate_bp, 0, 0))
            band.amount_minor += amount_of(ln)
            band.tax_minor += ln.tax_minor
        base = _doc(
            "return",
            store,
            _header(session, store),
            till_code=till.code if till else "",
            cashier=cashier.display_name if cashier else "",
            at=ret.occurred_at,
        )
        # What the cash drawer paid out (rounded) is the payment; the refund itself is the total.
        paid = ret.refund_minor + ret.cash_rounding_minor if ret.is_cash else ret.refund_minor
        entries = _card_entries(session, return_id=ret.id)
        refunded = [e.balance_after for e, _ in entries]
        note: ReceiptStoreCredit | None = None
        if ret.stored_value_account_id is not None:
            account = session.get(StoredValueAccount, ret.stored_value_account_id)
            assert account is not None
            note = ReceiptStoreCredit(
                account.code if reveal_code else mask_code(account.code),
                sum(e.amount_minor for e, _ in entries if e.kind == "issued"),
                account.expires_at,
            )
        return ReceiptDoc(
            **base,
            receipt_code=ret.receipt_code,
            lines=[
                # A receipt return shows the line as it was sold (M9); a no-receipt return
                # has no sale line, so it shows the product as it is now.
                ReceiptLine(
                    sold.name if sold else product.name,
                    sold.sku if sold else product.sku,
                    ln.quantity,
                    sold.unit_type if sold else product.unit_type,
                    ln.unit_price_minor,
                    amount_of(ln),
                    0,
                    ln.tax_rate_bp,
                )
                for ln, product, sold in rows
            ],
            amount_minor=ret.refund_minor - extra * ret.tax_minor,
            tax_minor=ret.tax_minor,
            total_minor=ret.refund_minor,
            bands=sorted(bands.values(), key=lambda b: b.rate_bp),
            payments=[
                ReceiptPayment(
                    ret.method,
                    _label(tenders, ret.method, store.default_locale),
                    paid,
                    ret.reference,
                    refunded[-1] if refunded else None,
                )
            ],
            cash_tendered_minor=0,
            change_minor=0,
            cash_rounding_minor=ret.cash_rounding_minor,
            is_copy=copy,
            is_manual=False,
            barcode=ret.receipt_code,
            cash_due_minor=paid if ret.is_cash else 0,
            store_credit=note,
        )

    def no_sale_slip(self, ctx: Ctx, reason: str, *, at: datetime | None = None) -> ReceiptDoc:
        assert ctx.store_id is not None and ctx.till_id is not None
        session = ctx.session
        store = session.get(Store, ctx.store_id)
        assert store is not None
        till = session.get(Till, ctx.till_id)
        user = session.get(User, ctx.actor.user_id) if ctx.actor.user_id else None
        base = _doc(
            "no_sale",
            store,
            _header(session, store),
            till_code=till.code if till else "",
            cashier=user.display_name if user else "",
            at=at or ctx.clock.now(),
        )
        return ReceiptDoc(
            **base,
            receipt_code="",
            lines=[],
            amount_minor=0,
            tax_minor=0,
            total_minor=0,
            bands=[],
            payments=[],
            cash_tendered_minor=0,
            change_minor=0,
            cash_rounding_minor=0,
            is_copy=False,
            is_manual=False,
            barcode="",
        )
