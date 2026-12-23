"""The e-mailed receipt, built from the same `ReceiptDoc` the till prints.

Shop-issued codes arrive masked in a sale's document; nothing else here reads a code. The
HTML is the plain text, escaped: no images, links or markup from shop or product data.
"""

from html import escape

from supermarket.fiscal.document import ReceiptDoc, ReceiptLine


def _money(minor: int, exponent: int) -> str:
    sign = "-" if minor < 0 else ""
    whole, fraction = divmod(abs(minor), 10**exponent)
    return f"{sign}{whole}.{fraction:0{exponent}d}" if exponent else f"{sign}{whole}"


def _name(line: ReceiptLine, locale: str) -> str:
    return line.name.get(locale) or next(iter(line.name.values()), line.sku)


def _text(doc: ReceiptDoc, store_name: str) -> str:
    def m(minor: int) -> str:
        return _money(minor, doc.currency_exponent)

    def money(minor: int) -> str:
        return f"{m(minor)} {doc.currency_code}"

    head = doc.header
    out = [store_name]
    out += [head[key] for key in ("address", "phone") if head.get(key)]
    if head.get("tax_id"):
        out.append(f"Tax ID: {head['tax_id']}")
    out += [
        "",
        f"Receipt: {doc.receipt_code}",
        f"Date: {doc.local_time[:16].replace('T', ' ')}",
        f"Till: {doc.till_code}  Cashier: {doc.cashier}",
        "",
    ]
    for line in doc.lines:
        quantity = (
            f"{_money(line.quantity, 3)} kg" if line.unit_type == "weight" else str(line.quantity)
        )
        out.append(_name(line, doc.locale))
        out.append(f"  {quantity} x {m(line.unit_price_minor)} = {m(line.amount_minor)}")
        out += [f"  {p.name}: {m(-p.discount_minor)}" for p in line.promotions]
    out += [
        f"Gift card {c.code_masked}: {m(c.amount_minor)} (balance {m(c.balance_after)})"
        for c in doc.card_loads
    ]
    out.append("")
    out += [f"Tax {band.rate_bp / 100:g}%: {m(band.tax_minor)}" for band in doc.bands]
    out.append(f"Total: {money(doc.total_minor)}")
    if doc.cash_rounding_minor:
        out.append(f"Cash rounding: {m(doc.cash_rounding_minor)}")
        out.append(f"Cash due: {money(doc.cash_due_minor)}")
    for pay in doc.payments:
        reference = f" ({pay.reference})" if pay.reference else ""
        balance = "" if pay.balance_after is None else f", balance {m(pay.balance_after)}"
        out.append(f"{pay.label}{reference}: {m(pay.amount_minor)}{balance}")
    if doc.cash_tendered_minor:
        out.append(f"Cash received: {m(doc.cash_tendered_minor)}")
        out.append(f"Change: {m(doc.change_minor)}")
    if doc.savings_minor:
        out.append(f"You saved: {money(doc.savings_minor)}")
    if doc.loyalty is not None:
        out += [
            "",
            f"Points earned: {doc.loyalty.points_earned}",
            f"Points used: {doc.loyalty.points_redeemed}",
            f"Points balance: {doc.loyalty.balance}",
        ]
    if head.get("footer"):
        out += ["", head["footer"]]
    return "\n".join(out) + "\n"


def receipt_email(doc: ReceiptDoc) -> tuple[str, str, str]:
    """(subject, plain text, HTML) of a sale receipt."""
    store_name = doc.header.get("legal_name", "")
    # One line: a header value with a line break cannot go into a message header.
    subject = " ".join(f"Receipt {doc.receipt_code} — {store_name}".split())
    body = _text(doc, store_name)
    html = (
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8"></head><body>'
        f'<pre dir="auto">{escape(body)}</pre></body></html>\n'
    )
    return subject, body, html
