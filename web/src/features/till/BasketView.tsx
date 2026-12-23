import { useTranslation } from "react-i18next";
import { formatQuantity } from "../../lib/format";
import { displayName } from "../products/types";
import { promotionName } from "../promotions/promotionText";
import type { BasketLine, BasketOut } from "./useBasket";
import { useTillMoney, useTillSession } from "./useTillSession";

/** A quantity as the cashier reads it: whole items, or grams as kg. */
export function lineQuantity(line: BasketLine, locale: string): string {
  return line.unit_type === "weight" ? formatQuantity(line.quantity / 1000, "weight", locale) : formatQuantity(line.quantity, "each", locale);
}

/** The basket's lines and the server's totals. Nothing here adds anything up. */
export function BasketView({ basket, selectedId, onSelect, onRemoveCustomer, onRemoveLoad, removeDisabled }: {
  basket: BasketOut | null;
  selectedId: string | null;
  onSelect: (id: string) => void;
  onRemoveCustomer: () => void;
  onRemoveLoad: (loadId: string) => void;
  removeDisabled: boolean;
}) {
  const { t, i18n } = useTranslation();
  const money = useTillMoney();
  const defaultLocale = useTillSession().device.store.default_locale;
  const lines = basket?.lines ?? [];
  const loads = basket?.card_loads ?? [];
  const nameOfPromotion = new Map(
    basket?.promotions.map((p) => [p.promotion_id, promotionName(p.name, i18n.language, defaultLocale)]),
  );
  const num = (text: string) => <bdi dir="ltr">{text}</bdi>;
  return (
    <>
      {basket?.customer && (
        <div role="group" aria-label={t("till.customer.member")} className="sell-member">
          <strong dir="auto">{basket.customer.name}</strong>
          {basket.customer.points_balance !== null && <span>{t("till.customer.points", { count: basket.customer.points_balance })}</span>}
          <button type="button" className="btn till-btn" disabled={removeDisabled} onClick={onRemoveCustomer}>{t("till.customer.remove")}</button>
        </div>
      )}
      <table className="sell-table" aria-label={t("till.sell.basket")}>
        <thead>
          <tr>
            <th scope="col">{t("till.sell.col.item")}</th>
            <th scope="col" className="num">{t("till.sell.col.quantity")}</th>
            <th scope="col" className="num">{t("till.sell.col.unitPrice")}</th>
            <th scope="col" className="num">{t("till.sell.col.discount")}</th>
            <th scope="col" className="num">{t("till.sell.col.amount")}</th>
          </tr>
        </thead>
        <tbody>
          {lines.length === 0 && loads.length === 0 && (
            <tr><td colSpan={5} className="sell-table__empty">{t("till.sell.empty")}</td></tr>
          )}
          {lines.map((line) => {
            const voided = line.voided_at !== null;
            const selected = !voided && line.id === selectedId;
            return (
              <tr
                key={line.id}
                aria-selected={selected}
                className={`sell-row${selected ? " sell-row--selected" : ""}${voided ? " sell-row--voided" : ""}`}
                onClick={voided ? undefined : () => onSelect(line.id)}
              >
                <td>
                  {displayName(line.name as Record<string, string>, i18n.language)}
                  {voided && <span className="sell-row__mark"> {t("till.sell.voided")}</span>}
                  {line.applications.map((a) => (
                    <div key={a.promotion_id} className="sell-row__promo">
                      <span dir="auto">{nameOfPromotion.get(a.promotion_id)}</span> {num(`-${money(a.discount_minor)}`)}
                    </div>
                  ))}
                </td>
                <td className="num">{num(lineQuantity(line, i18n.language))}</td>
                <td className="num">{num(money(line.unit_price_minor))}</td>
                <td className="num">{line.discount_minor > 0 ? num(`-${money(line.discount_minor)}`) : <span aria-label={t("till.sell.noDiscount")}>–</span>}</td>
                <td className="num">{num(money(line.amount_minor))}</td>
              </tr>
            );
          })}
          {loads.map((l) => (
            <tr key={l.id} className="sell-row">
              <td colSpan={4}>
                {t("till.giftCard.load")} <bdi dir="ltr">{l.code_masked}</bdi>{" "}
                <button type="button" className="btn till-btn" disabled={removeDisabled}
                  aria-label={t("till.giftCard.removeLoad", { code: l.code_masked })} onClick={() => onRemoveLoad(l.id)}>×</button>
              </td>
              <td className="num">{num(money(l.amount_minor))}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div role="group" aria-label={t("till.sell.total")} className="sell-total">
        <span className="sell-total__label">{t("till.sell.total")}</span>
        <span className="sell-total__amount" dir="ltr">{money(basket?.totals.total_minor ?? 0)}</span>
        {basket && basket.discount_minor > 0 && (
          <span className="sell-total__savings">{t("till.sell.savings", { amount: money(basket.discount_minor) })}</span>
        )}
        {basket && basket.totals.tax_minor > 0 && (
          <span className="sell-total__tax">{t("till.sell.tax", { amount: money(basket.totals.tax_minor) })}</span>
        )}
      </div>
    </>
  );
}

/** The line a dialog is about: name, quantity and current unit price, so nobody acts blind. */
export function LineSummary({ line }: { line: BasketLine }) {
  const { i18n } = useTranslation();
  const money = useTillMoney();
  return (
    <p className="sell-line">
      <strong>{displayName(line.name as Record<string, string>, i18n.language)}</strong>
      {" · "}
      <bdi dir="ltr">{lineQuantity(line, i18n.language)}</bdi>
      {" × "}
      <bdi dir="ltr">{money(line.unit_price_minor)}</bdi>
    </p>
  );
}
