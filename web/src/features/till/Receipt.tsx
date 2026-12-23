import i18next from "i18next";
import { isRtl } from "../../i18n";
import { formatMoney, formatQuantity } from "../../lib/format";
import { barcodeSvg } from "./barcode";
import type { ReceiptDoc } from "./checkoutApi";
import "./receipt.css";

export type { ReceiptDoc };

export function usableLocale(locale: string): string {
  try {
    return Intl.getCanonicalLocales(locale)[0] ?? "en";
  } catch {
    return "en";
  }
}

/** "5%", "12.5%": a rate in basis points, with no rounding. */
function ratePercent(bp: number): string {
  const whole = Math.trunc(bp / 100);
  const frac = String(bp % 100).padStart(2, "0").replace(/0+$/, "");
  return `${whole}${frac ? `.${frac}` : ""}%`;
}

/**
 * The receipt exactly as the server sent it: lines, tax bands, payments, cash rounding, the copy
 * marker, in the receipt's own locale and direction. Nothing is added up or recomputed here.
 * Rendered to static markup for printing, so it holds no state and uses no context.
 */
export function Receipt({ doc }: { doc: ReceiptDoc }) {
  const locale = usableLocale(doc.locale);
  const t = i18next.getFixedT(locale);
  const lang = locale.split("-")[0];
  const money = (minor: number) => formatMoney(minor, doc.currency_exponent, doc.currency_code, locale);
  const num = (text: string) => <bdi dir="ltr" className="receipt__num">{text}</bdi>;
  const nameOf = (name: Record<string, unknown>) => {
    const pick = name[lang] ?? name[locale] ?? name.en ?? Object.values(name)[0];
    return typeof pick === "string" ? pick : "";
  };
  const qty = (line: ReceiptDoc["lines"][number]) =>
    line.unit_type === "weight" ? formatQuantity(line.quantity / 1000, "weight", locale) : formatQuantity(line.quantity, "each", locale);
  // A sale line's discount includes its promotions, which are printed by name under it: what
  // is left (an override or a markdown label) is all that "Discount" may claim.
  const otherDiscount = (line: ReceiptDoc["lines"][number]) =>
    line.discount_minor - (line.promotions ?? []).reduce((sum, p) => sum + p.discount_minor, 0);
  const header = doc.header as Record<string, unknown>;
  const text = (k: string) => (typeof header[k] === "string" && header[k] !== "" ? (header[k] as string) : null);
  const title = doc.kind === "return" ? t("till.receipt.return") : doc.kind === "no_sale" ? t("till.receipt.noSale") : doc.is_manual ? t("till.receipt.manual") : null;
  const svg = barcodeSvg(doc.barcode, t("till.receipt.barcode"));
  const time = doc.local_time.slice(0, 16).replace("T", " ");
  const credit = doc.store_credit;
  const creditSvg = credit ? barcodeSvg(credit.code, t("till.receipt.creditBarcode")) : "";
  const date = (iso: string) => new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(new Date(iso));

  return (
    <article className="receipt" dir={isRtl(locale) ? "rtl" : "ltr"} lang={locale}>
      <header className="receipt__header">
        {text("legal_name") && <strong dir="auto">{text("legal_name")}</strong>}
        {text("address") && <div dir="auto">{text("address")}</div>}
        {text("tax_id") && <div>{t("till.receipt.taxId")} {num(text("tax_id")!)}</div>}
        {text("phone") && <div>{num(text("phone")!)}</div>}
      </header>
      {doc.is_copy && <p className="receipt__copy">{t("till.receipt.copy")}</p>}
      {title && <p className="receipt__title">{title}</p>}
      <dl className="receipt__meta">
        {doc.receipt_code && (
          <div><dt>{t("till.receipt.receipt")}</dt><dd><span className="receipt__code" dir="ltr">{doc.receipt_code}</span></dd></div>
        )}
        <div><dt>{t("till.receipt.time")}</dt><dd>{num(time)}</dd></div>
        <div><dt>{t("till.receipt.till")}</dt><dd>{num(doc.till_code)}</dd></div>
        <div><dt>{t("till.receipt.cashier")}</dt><dd dir="auto">{doc.cashier}</dd></div>
      </dl>
      {doc.lines.length > 0 && (
        <ul className="receipt__lines" aria-label={t("till.receipt.items")}>
          {doc.lines.map((line, i) => (
            <li key={i}>
              <div className="receipt__row">
                <span dir="auto">{nameOf(line.name)}</span>
                <span>{num(money(line.amount_minor))}</span>
              </div>
              <div className="receipt__sub">
                {num(`${qty(line)} × ${money(line.unit_price_minor)}`)}
                {otherDiscount(line) > 0 && <> · {t("till.receipt.discount")} {num(`-${money(otherDiscount(line))}`)}</>}
              </div>
              {line.promotions?.map((p, j) => (
                <div key={j} className="receipt__sub receipt__row">
                  <span dir="auto">{p.name}</span>
                  <span>{num(`-${money(p.discount_minor)}`)}</span>
                </div>
              ))}
            </li>
          ))}
        </ul>
      )}
      {(doc.card_loads?.length ?? 0) > 0 && (
        <ul className="receipt__lines receipt__loads" aria-label={t("till.receipt.cardLoads")}>
          {doc.card_loads!.map((l, i) => (
            <li key={i}>
              <div className="receipt__row">
                <span>{t("till.giftCard.load")} {num(l.code_masked)}</span>
                <span>{num(money(l.amount_minor))}</span>
              </div>
              <div className="receipt__sub">{t("till.receipt.cardBalance")} {num(money(l.balance_after))}</div>
            </li>
          ))}
        </ul>
      )}
      <div className="receipt__totals">
        {doc.amount_minor !== doc.total_minor && (
          <div className="receipt__row"><span>{t("till.receipt.subtotal")}</span><span>{num(money(doc.amount_minor))}</span></div>
        )}
        <div className="receipt__row receipt__row--total"><span>{t("till.receipt.total")}</span><span>{num(money(doc.total_minor))}</span></div>
        {/* Then the cash rounding, then the cash actually paid (or paid out) after it (M8). */}
        {doc.cash_rounding_minor !== 0 && (
          <>
            <div className="receipt__row"><span>{t("till.receipt.cashRounding")}</span><span>{num(money(doc.cash_rounding_minor))}</span></div>
            <div className="receipt__row receipt__row--due">
              <span>{doc.kind === "return" ? t("till.receipt.paidOut") : t("till.receipt.toPay")}</span>
              <span>{num(money(doc.cash_due_minor ?? 0))}</span>
            </div>
          </>
        )}
      </div>
      {doc.savings_minor > 0 && (
        <div className="receipt__row receipt__saved"><span>{t("till.receipt.saved")}</span><span>{num(money(doc.savings_minor))}</span></div>
      )}
      {doc.bands.length > 0 && (
        <table className="receipt__bands" aria-label={t("till.receipt.bands")}>
          <thead>
            <tr><th scope="col">{t("till.receipt.rate")}</th><th scope="col">{t("till.receipt.amount")}</th><th scope="col">{t("till.receipt.tax")}</th></tr>
          </thead>
          <tbody>
            {doc.bands.map((b) => (
              <tr key={b.rate_bp}>
                <td>{num(ratePercent(b.rate_bp))}</td>
                <td>{num(money(b.amount_minor))}</td>
                <td>{num(money(b.tax_minor))}</td>
              </tr>
            ))}
            <tr className="receipt__bands-total"><td>{t("till.receipt.tax")}</td><td /><td>{num(money(doc.tax_minor))}</td></tr>
          </tbody>
        </table>
      )}
      {doc.payments.length > 0 && (
        <ul className="receipt__payments" aria-label={t("till.receipt.payments")}>
          {doc.payments.map((p, i) => (
            <li key={i}>
              <div className="receipt__row"><span dir="auto">{p.label}</span><span>{num(money(p.amount_minor))}</span></div>
              {p.reference && <div className="receipt__sub">{num(p.reference)}</div>}
              {typeof p.balance_after === "number" && (
                <div className="receipt__sub">{t("till.receipt.cardBalance")} {num(money(p.balance_after))}</div>
              )}
            </li>
          ))}
        </ul>
      )}
      {doc.cash_tendered_minor > 0 && (
        <div className="receipt__row"><span>{t("till.receipt.cashTendered")}</span><span>{num(money(doc.cash_tendered_minor))}</span></div>
      )}
      {doc.change_minor > 0 && (
        <div className="receipt__row"><span>{t("till.receipt.change")}</span><span>{num(money(doc.change_minor))}</span></div>
      )}
      {doc.loyalty && (
        <div className="receipt__loyalty">
          {([["earned", doc.loyalty.points_earned], ["used", doc.loyalty.points_redeemed], ["balance", doc.loyalty.balance]] as const).map(([k, n]) => (
            <div key={k} className="receipt__row">
              <span>{t(`till.receipt.points.${k}`)}</span>
              <span>{num(formatQuantity(n, "each", locale))}</span>
            </div>
          ))}
        </div>
      )}
      {credit && (
        <section className="receipt__credit">
          <p className="receipt__title">{t("till.receipt.creditNote")}</p>
          <div className="receipt__row receipt__row--total"><span>{t("till.receipt.creditAmount")}</span><span>{num(money(credit.amount_minor))}</span></div>
          {creditSvg && <div className="receipt__barcode-box" dangerouslySetInnerHTML={{ __html: creditSvg }} />}
          <div className="receipt__credit-code"><span className="receipt__code" dir="ltr">{credit.code}</span></div>
          <div className="receipt__credit-expiry">
            {credit.expires_at ? t("till.receipt.creditExpires", { date: date(credit.expires_at) }) : t("till.receipt.creditNoExpiry")}
          </div>
        </section>
      )}
      {svg && <div className="receipt__barcode-box" dangerouslySetInnerHTML={{ __html: svg }} />}
      {text("footer") && <p className="receipt__footer" dir="auto">{text("footer")}</p>}
    </article>
  );
}
