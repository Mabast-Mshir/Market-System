import i18next from "i18next";
import { createElement, Fragment } from "react";
import type { Store } from "../../app/auth";
import { isRtl } from "../../i18n";
import { formatDateTime, formatQuantity } from "../../lib/format";
import { displayName } from "../products/types";
import { printElement } from "../till/printDoc";
import { usableLocale } from "../till/Receipt";
import { displayQuantity } from "./display";
import { grouped, inDigits, inWords, type Expiring } from "./expiry";
import "./expirySheet.css";

type Props = { items: readonly Expiring[]; days: number; category: string | null; store: Store; now: Date };

/**
 * The list on paper, for a round without a phone, in the shop's language. It never has a cost or a
 * value: it lies about in the shop. Rendered to static markup for printing, so it holds no state
 * and uses no context.
 */
export function ExpirySheet({ items, days, category, store, now }: Props) {
  const locale = usableLocale(store.default_locale);
  const t = i18next.getFixedT(locale);
  const box = <span className="expiry-sheet__box" />;
  return (
    <article className="expiry-sheet" dir={isRtl(locale) ? "rtl" : "ltr"} lang={locale}>
      <header>
        <div className="expiry-sheet__shop"><bdi>{store.name}</bdi></div>
        <h1>{t("expiry.title")}</h1>
        <p>
          {t("expiry.shownDays", { count: days })}
          {category !== null && <> · <bdi>{category}</bdi></>} · {t("expiry.sheet.printed")} <bdi>{formatDateTime(now.toISOString(), locale, store.timezone)}</bdi>
        </p>
      </header>
      <table>
        <thead>
          <tr>
            <th>{t("expiry.sheet.product")}</th>
            <th>{t("expiry.sheet.useBy")}</th>
            <th className="num">{t("expiry.sheet.left")}</th>
            <th className="tick">{t("expiry.sheet.reduced")}</th>
            <th className="tick">{t("expiry.sheet.thrownAway")}</th>
          </tr>
        </thead>
        <tbody>
          {grouped(items).map(({ group, items: rows }) => (
            <Fragment key={group}>
              <tr className="expiry-sheet__group"><th colSpan={5} scope="rowgroup">{t(`expiry.group.${group}`)}</th></tr>
              {rows.map((b) => (
                <tr key={b.batch_id}>
                  <td>
                    <bdi>{displayName(b.name, store.default_locale)}</bdi>
                    <div className="expiry-sheet__code"><bdi dir="ltr">{b.sku}</bdi>{b.lot_code && <> · {t("goodsIn.lot")} <bdi>{b.lot_code}</bdi></>}</div>
                  </td>
                  <td>{inWords(b.expiry_date, locale)}<div className="expiry-sheet__code"><bdi dir="ltr">{inDigits(b.expiry_date)}</bdi></div></td>
                  <td className="num">
                    {b.unit_type === "weight"
                      ? displayQuantity(b.quantity_remaining, "weight", locale)
                      : t("orders.pieces", { count: b.quantity_remaining, amount: formatQuantity(b.quantity_remaining, "each", locale) })}
                  </td>
                  {/* Goods past their date are never sold reduced. */}
                  <td className="tick">{group === "past" ? "—" : box}</td>
                  <td className="tick">{box}</td>
                </tr>
              ))}
            </Fragment>
          ))}
        </tbody>
      </table>
    </article>
  );
}

export function printExpirySheet(props: Props): void {
  printElement(createElement(ExpirySheet, props), "expiry-print-root", "printing-expiry");
}
