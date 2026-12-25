import type { Offer } from "../suppliers/types";
import type { Product, UnitType } from "../products/types";
import { formatMajor, parseMoney } from "../../lib/format";
import { baseUnitsText, parseBaseUnits, toAscii } from "../stock/quantity";
import { MAX_PACK_COST_MINOR, MAX_PACK_SIZE, MAX_PACKS, type Order, type OrderLine, type OrderLineIn, type OrderUpdateBody } from "./types";

/** One product of a draft as it is on the form: what is typed stays text until it is sent. */
export type LineDraft = {
  product_id: string;
  sku: string;
  name: Record<string, string>;
  unit_type: UnitType;
  discontinued: boolean;
  supplier_sku: string | null;
  /** The pack as the order or the supplier's list has it; null: this supplier does not list the product. */
  known: { pack_size: number; pack_cost_minor: number | null } | null;
  packs: string;
  pack: string;
  /** null: not touched, see `costText`. */
  cost: string | null;
};
export type OrderDraft = { supplier_id: string; expected_date: string; notes: string; lines: LineDraft[] };

export const EMPTY_DRAFT: OrderDraft = { supplier_id: "", expected_date: "", notes: "", lines: [] };

type Listed = Pick<OrderLine, "product_id" | "sku" | "name" | "unit_type" | "supplier_sku" | "pack_size" | "pack_cost_minor">;

function lineOf(row: Listed, packs: string, discontinued: boolean): LineDraft {
  const { product_id, sku, name, unit_type, supplier_sku, pack_size, pack_cost_minor } = row;
  return {
    product_id, sku, name, unit_type, discontinued, supplier_sku,
    known: { pack_size, pack_cost_minor },
    packs,
    pack: baseUnitsText(pack_size, unit_type),
    cost: null,
  };
}

export const lineOfOffer = (offer: Offer): LineDraft => lineOf(offer, "1", false);

/** A product the supplier does not list: how much is in a pack has to be typed. */
export const lineOfProduct = (p: Pick<Product, "id" | "sku" | "name" | "unit_type">): LineDraft => ({
  product_id: p.id, sku: p.sku, name: p.name, unit_type: p.unit_type, discontinued: false,
  supplier_sku: null, known: null, packs: "1", pack: "", cost: null,
});

export const draftOf = (order: Order | null): OrderDraft =>
  order === null
    ? EMPTY_DRAFT
    : {
        supplier_id: order.supplier_id,
        expected_date: order.expected_date ?? "",
        notes: order.notes ?? "",
        lines: order.lines.map((ln) => lineOf(ln, String(ln.packs), ln.discontinued)),
      };

const within = (n: number | null, min: number, max: number) => (n !== null && n >= min && n <= max ? n : null);

/** The cost field: what was typed, else the known cost, but only for the pack it is the cost of. */
export function costText(line: LineDraft, exponent: number): string {
  if (line.cost !== null) return line.cost;
  const cost = line.known?.pack_cost_minor ?? null;
  return cost !== null && parseBaseUnits(line.pack, line.unit_type) === line.known!.pack_size ? formatMajor(cost, exponent) : "";
}

/** What a line says; null: not valid. An empty cost is unknown, which is valid. */
export function readLine(line: LineDraft, exponent: number) {
  const typed = costText(line, exponent).trim();
  const cost = typed === "" ? null : within(parseMoney(toAscii(typed), exponent), 0, MAX_PACK_COST_MINOR);
  return {
    packs: within(parseBaseUnits(line.packs, "each"), 1, MAX_PACKS),
    packSize: within(parseBaseUnits(line.pack, line.unit_type), 1, MAX_PACK_SIZE),
    cost,
    costValid: typed === "" || cost !== null,
  };
}
export type LineValues = ReturnType<typeof readLine>;

export const isValid = (v: LineValues, costs: boolean) => v.packs !== null && v.packSize !== null && (!costs || v.costValid);

/** Null if the cost is unknown, or a number cannot be read, or it is too large to be exact. */
export function lineTotal(v: Pick<LineValues, "packs" | "cost">): number | null {
  if (v.packs === null || v.cost === null) return null;
  const total = v.packs * v.cost;
  return Number.isSafeInteger(total) ? total : null;
}

/** The whole order's cost, or null if that of any line is: never the sum of only some. */
export function orderTotal(lines: Pick<LineValues, "packs" | "cost">[]): number | null {
  let sum = 0;
  for (const v of lines) {
    const total = lineTotal(v);
    if (total === null) return null;
    sum += total;
  }
  return Number.isSafeInteger(sum) ? sum : null;
}

export type OrderBody = Omit<OrderUpdateBody, "expected_updated_at">;

/** What the form says, to be sent. The lines must be valid. A cost goes only with costs.view. */
export function bodyOf(draft: OrderDraft, costs: boolean, exponent: number): OrderBody {
  return {
    supplier_id: draft.supplier_id,
    expected_date: draft.expected_date || null,
    notes: draft.notes.trim() || null,
    lines: draft.lines.map((line): OrderLineIn => {
      const v = readLine(line, exponent);
      return {
        product_id: line.product_id,
        packs: v.packs!,
        pack_size: v.packSize!,
        ...(costs ? { pack_cost_minor: v.cost } : {}),
      };
    }),
  };
}

/** What the form shows, for telling whether anything was changed. */
export const shownAs = (draft: OrderDraft, exponent: number): string =>
  JSON.stringify([
    draft.supplier_id, draft.expected_date, draft.notes.trim(),
    draft.lines.map((ln) => [ln.product_id, ln.packs.trim(), ln.pack.trim(), costText(ln, exponent).trim()]),
  ]);

/** Whether the stored order says all that was sent: then it is saved, by an attempt whose answer
 *  was lost or by someone else. */
export function holds(stored: Order, sent: OrderBody): boolean {
  const byProduct = new Map(stored.lines.map((ln) => [ln.product_id, ln]));
  return (
    stored.supplier_id === sent.supplier_id &&
    stored.expected_date === (sent.expected_date ?? null) &&
    stored.notes === (sent.notes ?? null) &&
    stored.lines.length === sent.lines.length &&
    sent.lines.every((ln) => {
      const row = byProduct.get(ln.product_id);
      return (
        row !== undefined && row.packs === ln.packs && row.pack_size === ln.pack_size &&
        (ln.pack_cost_minor === undefined || row.pack_cost_minor === ln.pack_cost_minor)
      );
    })
  );
}

/**
 * The form as it goes on over `stored`, a newer version of the order. Without costs.view nobody
 * can change a pack that is on the order, so such lines take the pack stored now.
 */
export function rebase(draft: OrderDraft, stored: Order, costs: boolean): OrderDraft {
  if (costs) return draft;
  const byProduct = new Map(stored.lines.map((ln) => [ln.product_id, ln]));
  return {
    ...draft,
    lines: draft.lines.map((line) => {
      const row = byProduct.get(line.product_id);
      return row ? lineOf(row, line.packs, row.discontinued) : line;
    }),
  };
}
