import type { TFunction } from "i18next";
import { formatQuantity } from "../../lib/format";
import { displayQuantity } from "../stock/display";
import type { Suggestion } from "./types";

/** With fewer days of sales than this the average says little, and the reason says so. */
const FEW_DAYS = 7;

type Figures = Pick<Suggestion, "unit_type" | "balance" | "on_order" | "sold" | "sales_days">;

/** An average needs no more digits than people use: 6, 1.5, 0.35 kg. */
function average(perDay: number, unit: Figures["unit_type"], lang: string): string {
  const digits = unit === "weight" ? (perDay < 1 ? 2 : 1) : perDay < 10 ? 1 : 0;
  return new Intl.NumberFormat(lang, {
    maximumFractionDigits: digits,
    ...(unit === "weight" ? { style: "unit", unit: "kilogram" } : {}),
  }).format(perDay);
}

/** Why a product is suggested, in words: "12 left, 24 on order, sells about 6 a day". */
export function reasonText(s: Figures, t: TFunction, lang: string): string {
  const amount = (n: number) => displayQuantity(n, s.unit_type, lang);
  const parts: string[] = [];
  if (s.balance > 0) parts.push(t("suggestions.reason.left", { amount: amount(s.balance) }));
  else if (s.balance === 0) parts.push(t("suggestions.reason.none"));
  else parts.push(t("suggestions.reason.below", { amount: amount(-s.balance) }));
  if (s.on_order > 0) parts.push(t("suggestions.reason.onOrder", { amount: amount(s.on_order) }));

  const days = formatQuantity(s.sales_days, "each", lang);
  const perDay = s.sales_days > 0 ? s.sold / s.sales_days / (s.unit_type === "weight" ? 1000 : 1) : 0;
  const few = s.sales_days < FEW_DAYS;
  if (s.sales_days === 0) parts.push(t("suggestions.reason.noDays"));
  else if (s.sold <= 0) parts.push(t("suggestions.reason.noSales", { count: s.sales_days, days }));
  else if (perDay < (s.unit_type === "weight" ? 0.1 : 1)) {
    parts.push(t("suggestions.reason.sold", { count: s.sales_days, days, amount: amount(s.sold) }));
  } else {
    parts.push(t("suggestions.reason.perDay", { amount: average(perDay, s.unit_type, lang) }));
    if (few) parts.push(t("suggestions.reason.fewDays", { count: s.sales_days, days }));
  }
  return parts.join(t("suggestions.reason.and"));
}
