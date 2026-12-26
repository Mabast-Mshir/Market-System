import i18next from "i18next";
import { createElement } from "react";
import type { Store } from "../../app/auth";
import { isRtl } from "../../i18n";
import { formatDateTime, formatMoney, formatQuantity } from "../../lib/format";
import { displayName, type UnitType } from "../products/types";
import { displayQuantity } from "../stock/display";
import { printElement } from "../till/printDoc";
import { usableLocale } from "../till/Receipt";
import type { Count, ReviewLine, ReviewTotals } from "./types";
import "./countSheet.css";

type Props = { count: Count; lines: readonly ReviewLine[]; totals: ReviewTotals; withValue: boolean; everything: boolean; store: Store; now: Date };

/**
 * A posted count on paper, for the files, in the shop's language. Values are on it only if the
 * user may see them and asked for them. Rendered to static markup for printing, so it holds no
 * state and uses no context.
 */
export function CountSheet({ count, lines, totals, withValue, everything, store, now }: Props) {
  const locale = usableLocale(store.default_locale);
  const t = i18next.getFixedT(locale);
  const when = (iso: string) => formatDateTime(iso, locale, store.timezone);
  const by = (name: string | null, at: string) => t("goodsIn.by", { name: `\u2068${name ?? "—"}\u2069`, time: `\u2068${when(at)}\u2069` });
  const money = (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, locale);
  const number = (n: number) => formatQuantity(n, "each", locale);
  const amount = (n: number, unit: UnitType) => (unit === "weight" ? displayQuantity(n, unit, locale) : t("orders.pieces", { count: n, amount: number(n) }));
  const difference = (l: ReviewLine) => (l.difference === 0 ? t("counts.agrees") : t(l.difference < 0 ? "counts.missing" : "counts.extra", { quantity: amount(Math.abs(l.difference), l.unit_type) }));
  const scope = count.scope === "category" ? t("counts.ofCategory", { name: displayName(count.category_name ?? {}, store.default_locale) }) : t(`counts.scopes.${count.scope}`);
  const fact = (label: string, value: string) => <div><dt>{label}</dt><dd><bdi>{value}</bdi></dd></div>;
  return (
    <article className="count-sheet" dir={isRtl(locale) ? "rtl" : "ltr"} lang={locale}>
      <header>
        <div className="count-sheet__shop"><bdi>{store.name}</bdi></div>
        <h1>{t("counts.one")} <bdi dir="ltr">{count.number}</bdi></h1>
        <p><bdi>{scope}</bdi></p>
        <dl>
          {fact(t("goodsIn.started"), by(count.created_by_name, count.created_at))}
          {count.posted_at && fact(t("counts.postedBy"), by(count.posted_by_name, count.posted_at))}
          {fact(t("counts.totals.products"), number(totals.products))}
          {fact(t("counts.totals.different"), number(totals.different))}
          {withValue && totals.missing_minor !== null && fact(t("counts.totals.missing"), money(totals.missing_minor))}
          {withValue && totals.surplus_minor !== null && fact(t("counts.totals.extra"), money(totals.surplus_minor))}
          {withValue && (totals.without_cost ?? 0) > 0 && fact(t("counts.totals.withoutCost"), number(totals.without_cost!))}
        </dl>
        {!everything && <p>{t("counts.sheet.onlyDifferent")}</p>}
      </header>
      <table>
        <thead>
          <tr>
            <th>{t("goodsIn.product")}</th>
            <th className="num">{t("counts.countedColumn")}</th>
            <th className="num">{t("counts.expected")}</th>
            <th className="num">{t("counts.difference")}</th>
            {withValue && <th className="num">{t("counts.value")}</th>}
          </tr>
        </thead>
        <tbody>
          {lines.map((l) => (
            <tr key={l.product_id}>
              <td><bdi>{displayName(l.name, store.default_locale)}</bdi><div className="count-sheet__code"><bdi dir="ltr">{l.sku}</bdi></div></td>
              <td className="num">{amount(l.counted, l.unit_type)}</td>
              <td className="num">{amount(l.expected, l.unit_type)}</td>
              <td className="num">{difference(l)}{l.result === "failed" && <div className="count-sheet__code">{t("counts.sheet.failed")}</div>}</td>
              {withValue && <td className="num">{l.difference === 0 || l.value_minor === null ? "—" : <bdi>{money(l.value_minor)}</bdi>}</td>}
            </tr>
          ))}
        </tbody>
      </table>
      <footer>
        <p>{t("expiry.sheet.printed")} <bdi>{when(now.toISOString())}</bdi></p>
        <p className="count-sheet__sign">{t("counts.sheet.signature")}</p>
      </footer>
    </article>
  );
}

export function printCountSheet(props: Props): void {
  printElement(createElement(CountSheet, props), "count-print-root", "printing-count");
}
