import type { Waiting } from "../../components/StockScanBox";
import type { Remembered } from "../../lib/knownCodes";
import type { Moment } from "../../lib/moment";
import type { Area, LineProduct, PendingEntry } from "../../lib/pendingLines";
import { looksScanned, remember, type FormScan } from "../goods-in/lines";
import { MAX_DELTA } from "../stock/permissions";
import { baseUnitsText, parseBaseUnits } from "../stock/quantity";
import type { Entry } from "./types";

export const AREAS: readonly Area[] = ["shelf", "stockroom"];

/** When something was counted, and the entries of the same product and area that had no answer
 *  then: it came after them, and after nothing that was saved later. */
export type Counted = { when: Moment; after: readonly string[] };

/** One product as it is typed. */
export type CountForm = {
  product: LineProduct;
  area: Area;
  count: string;
  /** How many scans are in the count, or wait for it to be typed. */
  scans: number;
  /** The last one was of a whole case or a label with a weight: the count is right as it is. */
  counted: boolean;
  /** When it was counted: at the last scan. null: when it is saved, since it is typed. */
  when: Moment | null;
  /** What it came after, if `when` is known (`Counted`). A draft of an older page has none. */
  after?: readonly string[];
  /** Opened to count it again: what is there is replaced, and the page's own area does not matter. */
  again: boolean;
  /** What had been counted, and is not used: only to be read. */
  was: number | null;
  /** Codes in it that only this browser says the meaning of. */
  memory: Remembered[];
};
/** What is being counted by scanning every piece. `last` is what the last scan added, and `when`
 *  that was: a count is as old as its last piece. */
export type Tally = { product: LineProduct; area: Area; when: Moment; after?: readonly string[]; units: number; last: number; memory: Remembered[] };

export const newForm = (product: LineProduct, area: Area, over: Partial<CountForm> = {}): CountForm => ({
  product, area, count: "", scans: 0, counted: false, when: null, again: false, was: null, memory: [], ...over,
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
export function addScan(form: CountForm, found: FormScan, counted: Counted): CountForm | null {
  const { product } = form;
  const units = scanned(found, product);
  const whole = found.source === "case" || product.unit_type === "weight";
  const next = { ...form, scans: form.scans + 1, counted: whole, when: counted.when, after: counted.after, memory: remember(form.memory, found) };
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

export function addToTally(tally: Tally | null, product: LineProduct, area: Area, found: FormScan, units: number, { when, after }: Counted): Tally {
  return { product, area, when, after, units: (tally?.units ?? 0) + units, last: units, memory: remember(tally?.memory ?? [], found) };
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

/**
 * How a new count takes the place of `entries`, all that is known of the product in that area.
 * Those that never left this browser are given up. Whatever they, or others still waiting, were to
 * replace is then replaced by this one: nothing else will.
 */
export function replacing(entries: InArea["entries"], pending: readonly PendingEntry[]): { discard: string[]; replaces: string[] } {
  const all = new Set(entries.map((e) => e.id));
  for (const id of all) for (const other of pending.find((p) => p.id === id)?.values.replaces ?? []) all.add(other); // grows meanwhile
  const discard = pending.filter((p) => all.has(p.id) && !p.maybeStored).map((p) => p.id);
  return { discard, replaces: [...all].filter((id) => !discard.includes(id)) };
}

/** The entries that wait, as a scan remembers them: which product it is of is known only later. */
export const allWaiting = (pending: readonly PendingEntry[]): Waiting[] =>
  pending.map((p) => ({ id: p.id, product_id: p.product.id, area: p.values.area }));
/** Those of the product in this area: a new one comes after them. */
export const waitingOf = (productId: string, area: Area, waiting: readonly Waiting[]): string[] =>
  waiting.filter((w) => w.product_id === productId && w.area === area).map((w) => w.id);
