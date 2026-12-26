import i18next from "i18next";
import { createElement } from "react";
import type { Store } from "../../app/auth";
import { isRtl } from "../../i18n";
import { formatDay, formatMoney, formatQuantity } from "../../lib/format";
import { displayName } from "../products/types";
import { displayQuantity } from "../stock/display";
import { printElement } from "../till/printDoc";
import { usableLocale } from "../till/Receipt";
import { lineTotal, orderTotal } from "./orderForm";
import type { Order } from "./types";
import "./orderSheet.css";

type Props = { order: Order; store: Store; costs: boolean; now: Date };

/**
 * The order as the supplier gets it, on A4 and in the shop's language. The number is in the head
 * of the table, which every page repeats. Notes are for the shop only and stay off it, and an
 * unknown cost is an empty cell: that it is missing is no business of the supplier. Rendered to
 * static markup for printing, so it holds no state and uses no context.
 */
export function OrderSheet({ order, store, costs, now }: Props) {
  const locale = usableLocale(store.default_locale);
  const t = i18next.getFixedT(locale);
  const money = (minor: number | null) =>
    minor === null ? "—" : formatMoney(minor, store.currency_exponent, store.currency_code, locale);
  const date = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: store.timezone })
    .format(order.sent_at ? new Date(order.sent_at) : now);
  const priced = order.lines.map((ln) => ({ packs: ln.packs, cost: ln.pack_cost_minor }));
  const total = costs ? orderTotal(priced) : null; // left out when a cost is unknown
  const columns = costs ? 7 : 5;
  return (
    <article className="order-sheet" dir={isRtl(locale) ? "rtl" : "ltr"} lang={locale}>
      <header>
        <div className="order-sheet__shop"><bdi>{store.name}</bdi></div>
        <h1>{t("orders.sheet.title")} <bdi dir="ltr">{order.number}</bdi></h1>
        <dl>
          <div><dt>{t("orders.sheet.supplier")}</dt><dd><bdi>{order.supplier_name}</bdi></dd></div>
          <div><dt>{t("orders.sheet.date")}</dt><dd>{date}</dd></div>
          {order.expected_date && <div><dt>{t("orders.sheet.expected")}</dt><dd>{formatDay(order.expected_date, locale)}</dd></div>}
        </dl>
      </header>
      <table>
        <thead>
          <tr className="order-sheet__running">
            <td colSpan={columns}><bdi>{store.name}</bdi> · <bdi dir="ltr">{order.number}</bdi></td>
          </tr>
          <tr>
            <th className="num">{t("orders.sheet.no")}</th>
            <th>{t("orders.sheet.code")}</th>
            <th>{t("orders.sheet.product")}</th>
            <th className="num">{t("orders.sheet.packs")}</th>
            <th className="num">{t("orders.sheet.quantity")}</th>
            {costs && <th className="num">{t("orders.packCost")}</th>}
            {costs && <th className="num">{t("orders.lineTotal")}</th>}
          </tr>
        </thead>
        <tbody>
          {order.lines.map((ln, i) => {
            const amount = (n: number) =>
              ln.unit_type === "weight"
                ? displayQuantity(n, "weight", locale)
                : t("orders.pieces", { count: n, amount: formatQuantity(n, "each", locale) });
            return (
              <tr key={ln.id}>
                <td className="num">{formatQuantity(i + 1, "each", locale)}</td>
                <td>{ln.supplier_sku ? <bdi dir="ltr">{ln.supplier_sku}</bdi> : "—"}</td>
                <td><bdi>{displayName(ln.name, store.default_locale)}</bdi></td>
                <td className="num">{formatQuantity(ln.packs, "each", locale)} × {amount(ln.pack_size)}</td>
                <td className="num">{amount(ln.quantity)}</td>
                {costs && <td className="num">{money(ln.pack_cost_minor)}</td>}
                {costs && <td className="num">{money(lineTotal(priced[i]))}</td>}
              </tr>
            );
          })}
          {total !== null && (
            <tr className="order-sheet__total">
              <th colSpan={columns - 1} scope="row">{t("orders.total")}</th>
              <td className="num">{money(total)}</td>
            </tr>
          )}
        </tbody>
      </table>
    </article>
  );
}

export function printOrderSheet(props: Props): void {
  printElement(createElement(OrderSheet, props), "order-print-root", "printing-order");
}
