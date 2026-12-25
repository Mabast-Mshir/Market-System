import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import { formatDateTime, formatDay, formatMoney, formatQuantity } from "../../lib/format";
import { displayName, type UnitType } from "../products/types";
import { displayQuantity } from "../stock/display";

/** Quantities, dates and names as the pages of deliveries say them. */
export function useWords() {
  const { t, i18n } = useTranslation();
  const store = useAuth().me!.store;
  const lang = i18n.resolvedLanguage ?? "en";
  /** "36 pieces" or "2.500 kg". */
  const amount = (n: number, unit: UnitType) =>
    unit === "weight" ? displayQuantity(n, unit, lang) : t("orders.pieces", { count: n, amount: displayQuantity(n, unit, lang) });
  const when = (iso: string) => formatDateTime(iso, lang, store.timezone);
  /** Keeps a name or a time in one piece beside text of the other direction. */
  const apart = (text: string) => `\u2068${text}\u2069`;
  return {
    amount,
    /** Who and when: "Layla, 25 Dec 2026, 10:20". For an element without dir="auto". */
    by: (name: string | null, at: string) => t("goodsIn.by", { name: apart(name ?? "—"), time: apart(when(at)) }),
    /** "3 × 12 = 36 pieces" if it is a number of whole packs. */
    packed: (n: number, pack: number | null, unit: UnitType) =>
      pack !== null && pack > 1 && n >= pack && n % pack === 0
        ? t("goodsIn.packsBy", { packs: formatQuantity(n / pack, "each", lang), size: displayQuantity(pack, unit, lang), total: amount(n, unit) })
        : amount(n, unit),
    day: (iso: string) => formatDay(iso, lang),
    when,
    money: (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, lang),
    percent: (part: number) => new Intl.NumberFormat(lang, { style: "percent", maximumFractionDigits: 0 }).format(part),
    name: (row: { name: Record<string, string> }) => displayName(row.name, store.default_locale),
  };
}
export type Words = ReturnType<typeof useWords>;
