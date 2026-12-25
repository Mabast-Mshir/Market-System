import { formatMajor, parseMoney } from "../../lib/format";
import type { LineProduct, LineRef, LineValues, PendingLine } from "../../lib/pendingLines";
import type { Remembered } from "../../lib/knownCodes";
import { unitCostMicro } from "../../lib/cost";
import { MAX_PACK_COST_MINOR, MAX_PACK_SIZE, type Order } from "../purchasing/types";
import { baseUnitsText, parseBaseUnits, toAscii } from "../stock/quantity";
import type { ReceiptLine } from "./types";

/** A line of the delivery as the page shows it: the clerk's own version while it is pending. */
export type Row = {
  id: string;
  version: number;
  product: LineProduct;
  values: LineValues;
  stored: ReceiptLine | null;
  pending: PendingLine | null;
};

export const productOf = (line: ReceiptLine): LineProduct => ({
  id: line.product_id, name: line.name, unit_type: line.unit_type, track_expiry: line.track_expiry,
});
export const valuesOf = ({ product_id, quantity, damaged_quantity, lot_code, expiry_date }: ReceiptLine): LineValues => ({
  product_id, quantity, damaged_quantity, lot_code, expiry_date,
});

/** The delivery as read with what is pending on top, the oldest line first. */
export function rowsOf(lines: readonly ReceiptLine[], pending: readonly PendingLine[]): Row[] {
  const mine = new Map(pending.map((p) => [p.id, p]));
  const own = (p: PendingLine, stored: ReceiptLine | null): Row => ({ id: p.id, version: p.version, product: p.product, values: p.values, stored, pending: p });
  const rows = lines.map((l): Row => {
    const p = mine.get(l.id);
    mine.delete(l.id);
    return p ? own(p, l) : { id: l.id, version: l.version, product: productOf(l), values: valuesOf(l), stored: l, pending: null };
  });
  return [...rows, ...[...mine.values()].map((p) => own(p, null))];
}

/** What each line of the order still waits for, in base units, with this delivery counted in. */
export function toCome(order: Order, rows: readonly Row[]): Map<string, number> {
  const good = new Map<string, number>();
  for (const row of rows) if (!row.pending?.deleted) good.set(row.product.id, (good.get(row.product.id) ?? 0) + row.values.quantity);
  return new Map(order.lines.map((ln) => [ln.product_id, ln.quantity - ln.quantity_received - (good.get(ln.product_id) ?? 0)]));
}

// ---- dates ------------------------------------------------------------------------------------

export type DateText = { d: string; m: string; y: string };
export const NO_DATE: DateText = { d: "", m: "", y: "" };
export const dateTextOf = (iso: string | null): DateText => {
  if (!iso) return NO_DATE;
  const [y, m, d] = iso.split("-");
  return { d, m, y };
};

/** The date typed; null if nothing is, undefined if it is none. A year may have two digits. */
export function readDate(text: DateText): string | null | undefined {
  const [d, m, y] = [text.d, text.m, text.y].map((s) => toAscii(s.trim()));
  if (d === "" && m === "" && y === "") return null;
  // "20" is the beginning of a year with four digits.
  if (!/^\d{1,2}$/.test(d) || !/^\d{1,2}$/.test(m) || !/^((?!20)\d{2}|20\d{2})$/.test(y)) return undefined;
  const iso = `${y.length === 2 ? `20${y}` : y}-${m.padStart(2, "0")}-${d.padStart(2, "0")}`;
  const date = new Date(`${iso}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().startsWith(iso) ? iso : undefined;
}

export type DateDoubt = "expired" | "soon" | "far" | null;
/** `today` is the business day. Goods may be received on their last day. */
export function doubtOf(date: string | null | undefined, today: string): DateDoubt {
  if (!date) return null;
  if (date < today) return "expired";
  const days = (Date.parse(date) - Date.parse(today)) / 86_400_000;
  if (days <= 3) return "soon";
  const [y, rest] = [today.slice(0, 4), today.slice(4)];
  return date > `${Number(y) + 2}${rest}` ? "far" : null;
}

// ---- the form ---------------------------------------------------------------------------------

/** One line as it is typed. null: not touched or not opened, so what is known is shown. */
export type LineForm = {
  /** The line that is changed; null: a new one. */
  line: LineRef | null;
  product: LineProduct;
  /** How many scans are in the count, or wait for it to be typed. */
  scans: number;
  /** The last of them was of a whole case or a label with a weight: the count is right as it is. */
  counted: boolean;
  /** null: as the product is packed. `typedIn`: fixed only because the count was typed in it. */
  unit: "packs" | "base" | null;
  typedIn: boolean;
  count: string;
  pack: string | null;
  damaged: string | null;
  date: DateText | null;
  lot: string;
  cost: { cost: string; pack: string } | null;
  /** Codes in it that only this browser says the meaning of. */
  memory: Remembered[];
};

/** A scan as far as a form counts it. */
export type FormScan = { product_id: string; source: string; quantity: number | null; memory?: string };
/** The codes to be asked about again, each once. */
export function remember(memory: readonly Remembered[], { memory: code, product_id, source, quantity }: FormScan): Remembered[] {
  return code === undefined || memory.some((m) => m.code === code) ? [...memory] : [...memory, { code, product_id, source, quantity }];
}

export const newForm = (product: LineProduct, over: Partial<LineForm> = {}): LineForm => ({
  line: null, product, scans: 0, counted: false, unit: null, typedIn: false, count: "", pack: null, damaged: null, date: null, lot: "", cost: null, memory: [], ...over,
});

export function formOf(row: Row, exponent: number): LineForm {
  const { values: v, product } = row;
  const unit = product.unit_type;
  const size = row.stored?.pack_size ?? 1;
  const packs = unit === "each" && size > 1 && v.quantity > 0 && v.quantity % size === 0;
  return newForm(product, {
    line: { id: row.id, version: row.version },
    unit: packs ? "packs" : "base",
    count: packs ? String(v.quantity / size) : baseUnitsText(v.quantity, unit),
    pack: packs ? String(size) : null,
    damaged: v.damaged_quantity > 0 ? baseUnitsText(v.damaged_quantity, unit) : null,
    date: v.expiry_date ? dateTextOf(v.expiry_date) : null,
    lot: v.lot_code ?? "",
    cost: v.pack_size !== undefined && v.pack_cost_minor !== undefined
      ? { cost: v.pack_cost_minor === null ? "" : formatMajor(v.pack_cost_minor, exponent), pack: baseUnitsText(v.pack_size, unit) }
      : null,
  });
}

/** Eight digits or more are a barcode that was scanned into the wrong box. */
export const looksScanned = (text: string) => /^\d{8,}$/.test(toAscii(text.trim()));

export type Known = {
  /** The pack to count in: the order's, else the supplier's. */
  pack: number | null;
  track: boolean | null;
  cost: { pack: number; minor: number } | null;
};
type FieldError = "count" | "whole" | "kg" | "barcode" | "pack" | "dateNeeded" | "dateInvalid" | "lot" | "cost" | "costPack";
export type ReadForm = {
  unit: "packs" | "base";
  quantity: number | null;
  damaged: number | null;
  date: string | null | undefined;
  errors: { count?: FieldError; pack?: FieldError; damaged?: FieldError; date?: FieldError; lot?: FieldError; cost?: FieldError; costPack?: FieldError };
  /** null while something is wrong. */
  values: LineValues | null;
};

export function readForm(form: LineForm, known: Known, exponent: number): ReadForm {
  const weight = form.product.unit_type === "weight";
  const errors: ReadForm["errors"] = {};
  const unit = weight ? "base" : (form.unit ?? ((known.pack ?? 1) > 1 ? "packs" : "base"));
  const read = (text: string, kind: "each" | "weight"): number | FieldError => {
    if (looksScanned(text)) return "barcode";
    return parseBaseUnits(text, kind) ?? (kind === "weight" ? "kg" : "whole");
  };
  const size = unit === "packs" ? parseBaseUnits(form.pack ?? String(known.pack ?? ""), "each") : 1;
  if (size === null || size < 1 || size > MAX_PACK_SIZE) errors.pack = "pack";

  let damaged: number | null = 0;
  if (form.damaged !== null && form.damaged.trim() !== "") {
    const got = read(form.damaged, form.product.unit_type);
    if (typeof got === "string") [errors.damaged, damaged] = [got, null];
    else damaged = got;
  }
  let count: number | null = null;
  if (form.count.trim() === "") count = damaged ? 0 : null; // all of it was damaged
  else {
    const got = read(form.count, unit === "packs" ? "each" : form.product.unit_type);
    if (typeof got === "string") errors.count = got;
    else count = got;
  }
  if (!errors.count && (count === null || (count === 0 && !damaged))) errors.count = "count";
  const quantity = count === null || errors.pack ? null : count * size!;

  const date = form.date ? readDate(form.date) : null;
  if (date === undefined) errors.date = "dateInvalid";
  else if (date === null && known.track && quantity !== 0) errors.date = "dateNeeded";
  const lot = form.lot.trim() || null;
  if (lot && !date && !errors.date) errors.lot = "lot";

  let cost: Pick<LineValues, "pack_size" | "pack_cost_minor"> = {};
  if (form.cost) {
    const text = form.cost.cost.trim();
    const minor = text === "" ? null : parseMoney(toAscii(text), exponent);
    const pack = parseBaseUnits(form.cost.pack, form.product.unit_type);
    if (text !== "" && (minor === null || minor > MAX_PACK_COST_MINOR)) errors.cost = "cost";
    if (pack === null || pack < 1 || pack > MAX_PACK_SIZE) errors.costPack = "costPack";
    else cost = { pack_size: pack, pack_cost_minor: minor };
  }
  const ok = Object.keys(errors).length === 0 && quantity !== null && damaged !== null;
  return {
    unit, quantity, damaged, date, errors,
    values: ok
      ? { product_id: form.product.id, quantity, damaged_quantity: damaged!, lot_code: lot, expiry_date: date ?? null, ...cost }
      : null,
  };
}

/**
 * The form with one more scan of its product counted in: a case as one pack of its size, a label
 * as its weight, a piece as one more of what is being counted. null if that cannot be known.
 */
export function addScan(before: LineForm, found: FormScan, known: Known, exponent: number): LineForm | null {
  const form = { ...before, memory: remember(before.memory, found) };
  const scans = form.scans + 1;
  const empty = form.count.trim() === "";
  const { quantity: size } = found;
  const now = readForm(form, known, exponent);
  const units = now.errors.count || now.errors.pack ? null : now.quantity;
  if (form.product.unit_type === "weight") {
    if (size === null || (!empty && units === null)) return null;
    return { ...form, scans, counted: true, count: baseUnitsText((empty ? 0 : units!) + size, "weight") };
  }
  if (found.source === "case" && size !== null) {
    if (empty) return { ...form, scans, counted: true, unit: "packs", pack: String(size), count: "1" };
    if (units === null) return null;
    return now.unit === "packs" && units % size === 0
      ? { ...form, scans, counted: true, pack: String(size), count: String(units / size + 1) }
      : { ...form, scans, counted: true, unit: "base", count: String(units + size) };
  }
  if (empty) return { ...form, scans, counted: false, unit: now.unit, count: String(scans) };
  const count = parseBaseUnits(form.count, "each");
  return count === null ? null : { ...form, scans, counted: false, unit: now.unit, count: String(count + 1) };
}

/** The form of a product that was scanned. A single piece, or a product without its weight, only
 *  says which one it is: how much came has to be counted, or scanned on. */
export function scanForm(product: LineProduct, found: FormScan, known: Known, exponent: number): LineForm {
  const form = newForm(product);
  if (found.source === "name") return form;
  const whole = found.quantity !== null && (product.unit_type === "weight" || found.source === "case");
  return (whole && addScan(form, found, known, exponent)) || { ...form, scans: 1, memory: remember([], found) };
}

/** So many are asked about, or five times what is expected if that is over 100 (pieces or kg). */
const MANY = { each: 10_000, weight: 1_000_000 };
export function hardlyRight(units: number, unit: LineProduct["unit_type"], expected: number | null): boolean {
  const size = unit === "weight" ? 1000 : 1;
  return units > MANY[unit] || (expected !== null && units > 100 * size && units > 5 * Math.max(expected, 0));
}

/** The goods are past their date: none of them goes into stock. */
export const asDamaged = (v: LineValues): LineValues => ({ ...v, quantity: 0, damaged_quantity: v.damaged_quantity + v.quantity });

/** How much a cost differs from another, by piece or gram, if by more than a tenth: 0.2 is 20% more. */
export function bigChange(now: { pack: number; minor: number }, before: { pack: number; minor: number }): number | null {
  const [a, b] = [unitCostMicro(now.minor, now.pack), unitCostMicro(before.minor, before.pack)];
  return b > 0 && Math.abs(a - b) * 10 > b ? (a - b) / b : null;
}
