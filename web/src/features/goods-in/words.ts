import { useTranslation } from "react-i18next";
import { useAuth } from "../../app/auth";
import type { Meaning, Remembered } from "../../lib/knownCodes";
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
  /** Only the time, if it was today. */
  const lately = (iso: string) => {
    const dayOf = (d: Date) => d.toLocaleDateString("en-CA", { timeZone: store.timezone });
    const at = new Date(iso);
    return dayOf(at) === dayOf(new Date()) ? new Intl.DateTimeFormat(lang, { timeStyle: "short", timeZone: store.timezone }).format(at) : when(iso);
  };
  /** Keeps a name or a time in one piece beside text of the other direction. */
  const apart = (text: string) => `\u2068${text}\u2069`;
  const name = (row: { name: Record<string, string> }) => displayName(row.name, store.default_locale);
  return {
    amount,
    /** A value or a number beside other text of either direction. */
    apart,
    /** A document's number in the middle of a sentence: in one piece, and never over two lines. */
    document: (number: string) => `\u2066${number.replaceAll("-", "\u2011")}\u2069`,
    number: (n: number) => formatQuantity(n, "each", lang),
    /** What the server says of a code that was taken from memory. */
    codeNow: ({ code, product_id, quantity }: Remembered, now: Meaning): string => {
      if (now === null) return t("scanBox.codeGone", { code });
      if (now.product_id !== product_id) return t("scanBox.codeOther", { code, name: name(now) });
      const size = (n: number | null) => (n === null ? "—" : amount(n, now.unit_type));
      return t("scanBox.codeSize", { code, now: size(now.quantity), was: size(quantity) });
    },
    /** Who and when: "Layla, 25 Dec 2026, 10:20". For an element without dir="auto". */
    by: (name: string | null, at: string, short = false) => t("goodsIn.by", { name: apart(name ?? "—"), time: apart((short ? lately : when)(at)) }),
    /** "3 × 12 = 36 pieces" if it is a number of whole packs. */
    packed: (n: number, pack: number | null, unit: UnitType) =>
      pack !== null && pack > 1 && n >= pack && n % pack === 0
        ? t("goodsIn.packsBy", { packs: formatQuantity(n / pack, "each", lang), size: displayQuantity(pack, unit, lang), total: amount(n, unit) })
        : amount(n, unit),
    day: (iso: string) => formatDay(iso, lang),
    lately,
    /** "25 minutes", or "3 hours" from two hours on. */
    lasted: (seconds: number) => {
      const [value, unit] = seconds >= 7200 ? [seconds / 3600, "hour"] : [seconds / 60, "minute"];
      return new Intl.NumberFormat(lang, { style: "unit", unit, unitDisplay: "long", maximumFractionDigits: 0 }).format(value);
    },
    when,
    money: (minor: number) => formatMoney(minor, store.currency_exponent, store.currency_code, lang),
    percent: (part: number) => new Intl.NumberFormat(lang, { style: "percent", maximumFractionDigits: 0 }).format(part),
    name,
  };
}
export type Words = ReturnType<typeof useWords>;
