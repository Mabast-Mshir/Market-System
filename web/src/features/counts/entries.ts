import type { Remembered } from "../../lib/knownCodes";
import type { Area, LineProduct, PendingEntry } from "../../lib/pendingLines";
import { looksScanned, remember, type FormScan } from "../goods-in/lines";
import { MAX_DELTA } from "../stock/permissions";
import { baseUnitsText, parseBaseUnits } from "../stock/quantity";
import type { Entry } from "./types";

export const AREAS: readonly Area[] = ["shelf", "stockroom"];

/** One product as it is typed. */
export type CountForm = {
  product: LineProduct;
  area: Area;
  count: string;
  /** How many scans are in the count, or wait for it to be typed. */
  scans: number;
  /** The last one was of a whole case or a label with a weight: the count is right as it is. */
  counted: boolean;
  /** Opened to count it again: what is there is replaced, and the page's own area does not matter. */
  again: boolean;
  /** Codes in it that only this browser says the meaning of. */
  memory: Remembered[];
};
/** What is being counted by scanning every piece. `last` is what the last scan added. */
export type Tally = { product: LineProduct; units: number; last: number; memory: Remembered[] };

export const newForm = (product: LineProduct, area: Area, over: Partial<CountForm> = {}): CountForm => ({
  product, area, count: "", scans: 0, counted: false, again: false, memory: [], ...over,
});

export type Fault = "count" | "whole" | "kg" | "barcode" | "tooMany";
/** What was typed, in pieces or grams; or what is wrong with it. None at all is typed as 0. */
export function readCount({ count, product }: Pick<CountForm, "count" | "product">): number | Fault {
  if (count.trim() === "") return "count";
  if (looksScanned(count)) return "barcode";
  const units = parseBaseUnits(count, product.unit_type);
  if (units === null) return product.unit_type === "weight" ? "kg" : "whole";
  return units > MAX_DELTA ? "tooMany" : units;
}

/** How much one scan is: a case its pieces, a label its weight, else one piece. null: it has to be weighed. */
export function scanned(found: FormScan, product: LineProduct): number | null {
  if (product.unit_type === "weight") return found.quantity;
  return found.source === "case" ? (found.quantity ?? 1) : 1;
}

/** The form with one more scan of its product; null if that cannot be added to what is typed.
 *  A first piece only says which product it is: a second one makes two. */
export function addScan(form: CountForm, found: FormScan): CountForm | null {
  const { product } = form;
  const units = scanned(found, product);
  const whole = found.source === "case" || product.unit_type === "weight";
  const next = { ...form, scans: form.scans + 1, counted: whole, memory: remember(form.memory, found) };
  if (units === null) return null;
  if (form.count.trim() === "") {
    const before = form.scans; // pieces scanned that are not written in the field yet
    return whole
      ? { ...next, count: baseUnitsText(units + (product.unit_type === "each" ? before : 0), product.unit_type) }
      : { ...next, count: before === 0 ? "" : String(before + 1) };
  }
  const now = readCount(form);
  return typeof now === "string" ? null : { ...next, count: baseUnitsText(now + units, product.unit_type) };
}

export function addToTally(tally: Tally | null, product: LineProduct, found: FormScan, units: number): Tally {
  return { product, units: (tally?.units ?? 0) + units, last: units, memory: remember(tally?.memory ?? [], found) };
}

/** What a count has of a product in one area, as far as this browser knows. */
export type InArea = { units: number; entries: readonly { id: string; quantity: number; by: string | null; mine: boolean }[] };

/** `pending` counts too, but for what a later entry of this user replaces, or the server refused. */
export function inAreas(productId: string, stored: readonly Entry[], pending: readonly PendingEntry[]): Record<Area, InArea> {
  const replaced = new Set(pending.filter((p) => !p.problem).flatMap((p) => p.values.replaces ?? []));
  const waiting = pending.filter((p) => p.product.id === productId && !p.problem && !replaced.has(p.id));
  const ids = new Set(pending.map((p) => p.id));
  const of = (area: Area): InArea => {
    const entries = [
      ...stored.filter((e) => e.product_id === productId && e.area === area && !e.not_found && !replaced.has(e.id) && !ids.has(e.id))
        .map((e) => ({ id: e.id, quantity: e.quantity, by: e.counted_by_name, mine: false })),
      ...waiting.filter((p) => p.values.area === area).map((p) => ({ id: p.id, quantity: p.values.quantity, by: null, mine: true })),
    ];
    return { units: entries.reduce((sum, e) => sum + e.quantity, 0), entries };
  };
  return { shelf: of("shelf"), stockroom: of("stockroom") };
}
