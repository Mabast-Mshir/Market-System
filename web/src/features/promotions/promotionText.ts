import type { TFunction } from "i18next";
import type { components } from "../../api/schema";

export type PromotionSummary = components["schemas"]["SummaryOut"];

/**
 * A promotion's stored {locale: text} name, picked as the server picks it for receipts: the
 * screen's locale (or its language), else the store default's, else any.
 */
export function promotionName(name: Record<string, string>, locale: string, defaultLocale: string): string {
  return name[locale] || name[locale.split("-")[0]] || name[defaultLocale] || Object.values(name)[0] || "";
}

/** Basis points as a percentage: 1250 -> 12.5. */
const percent = (bp: number) => bp / 100;

/**
 * The single place that turns a promotion into words ("3 for 5.00", "Buy 2 get 1 free").
 * The server guarantees that the values a kind needs are present.
 */
export function promotionText(
  summary: PromotionSummary,
  t: TFunction,
  formatMoney: (minor: number) => string,
): string {
  const { kind, x, y, percent_bp: bp, amount_minor: amount, price_minor: price, min_spend_minor: min } = summary;
  switch (kind) {
    case "percent_off":
      return t("promotions.text.percentOff", { percent: percent(bp!) });
    case "amount_off":
      return t("promotions.text.amountOff", { amount: formatMoney(amount!) });
    case "fixed_price":
      return t("promotions.text.fixedPrice", { price: formatMoney(price!) });
    case "x_for_price":
      return t("promotions.text.xForPrice", { x, price: formatMoney(price!) });
    case "buy_x_get_y":
      return bp === 10000
        ? t("promotions.text.buyGetFree", { x, y })
        : t("promotions.text.buyGetPercent", { x, y, percent: percent(bp!) });
    case "basket_threshold": {
      const spend = formatMoney(min!);
      return amount !== null
        ? t("promotions.text.spendGetAmount", { min: spend, amount: formatMoney(amount) })
        : t("promotions.text.spendGetPercent", { min: spend, percent: percent(bp!) });
    }
  }
}
