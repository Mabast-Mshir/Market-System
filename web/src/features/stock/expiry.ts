import type { components } from "../../api/schema";

type Schemas = components["schemas"];
/** A batch on the expiry list. */
export type Expiring = Schemas["ExpiringOut"];
export type ExpiringPage = Schemas["ExpiringPage"];
/** Goods of a product that no batch holds: their date is only on the packs. */
export type Undated = Schemas["UndatedOut"];
export type UndatedPage = Schemas["UndatedPage"];
/** What can be thrown away from the list. */
export type Goods = Expiring | Undated;
export const isDated = (goods: Goods): goods is Expiring => "batch_id" in goods;
export const goodsKey = (goods: Goods): string => (isDated(goods) ? goods.batch_id : `undated ${goods.product_id}`);
/** Null while the product is being counted, for someone who may not see it then. */
export const leftOf = (goods: Goods): number | null => (isDated(goods) ? goods.quantity_remaining : goods.quantity);

export const EXPIRY = "/stock/expiry";
export const WASTE = "/stock/waste";

export const GROUPS = ["past", "today", "tomorrow", "week", "later"] as const;
export type Group = (typeof GROUPS)[number];

/** `daysLeft` is the server's: counted from the shop's business day, not from the phone's clock. */
export function groupOf(daysLeft: number): Group {
  if (daysLeft < 0) return "past";
  if (daysLeft === 0) return "today";
  if (daysLeft === 1) return "tomorrow";
  return daysLeft <= WEEK ? "week" : "later";
}
export const grouped = (items: readonly Expiring[]): { group: Group; items: Expiring[] }[] =>
  GROUPS.map((group) => ({ group, items: items.filter((i) => groupOf(i.days_left) === group) })).filter((g) => g.items.length > 0);

/** How far ahead the list looks: a week at first, or as far as the shop wants to be warned. */
const WEEK = 7;
const STEPS = [14, 30, 60];
export const firstWindow = (alertDays: number | undefined): number => Math.max(WEEK, alertDays ?? WEEK);
/** The next longer window; undefined at the server's limit. */
export const longerWindow = (days: number): number | undefined => STEPS.find((s) => s > days);

/** "2026-12-26" as it is printed on a pack: 26/12/2026. */
export const inDigits = (iso: string): string => iso.split("-").reverse().join("/");
/** The same day in words: "Saturday, December 26". It belongs to no timezone. */
export const inWords = (iso: string, locale: string): string =>
  new Intl.DateTimeFormat(locale, { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`));
