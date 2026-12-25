/**
 * Mirrors api/src/supermarket/stock/rules.py (ADJUSTMENT_PERMISSIONS and the sign rules).
 * Keep the two in step; the server is the authority and re-checks everything.
 */
export type MovementType =
  | "received" | "sold" | "customer_return" | "supplier_return" | "damaged" | "expired"
  | "unknown_loss" | "count_correction" | "transfer_in" | "transfer_out" | "opening_balance"
  | "receipt_correction";

export const MOVEMENT_TYPES: readonly MovementType[] = [
  "received", "sold", "customer_return", "supplier_return", "damaged", "expired",
  "unknown_loss", "count_correction", "transfer_in", "transfer_out", "opening_balance",
  "receipt_correction",
];

/** Largest allowed size of one quantity change, in base units (pieces or grams). */
export const MAX_DELTA = 10 ** 12;

/** Movement types that can be recorded by hand, and the permission each needs. */
export const ADJUSTMENT_PERMISSIONS = {
  damaged: "stock.record_waste",
  expired: "stock.record_waste",
  unknown_loss: "stock.adjust",
  count_correction: "stock.adjust",
  opening_balance: "stock.adjust",
} as const satisfies Partial<Record<MovementType, string>>;

/** 1 = must increase stock, -1 = must decrease it, 0 = either. */
export const SIGNS: Record<MovementType, 1 | -1 | 0> = {
  received: 1,
  sold: -1,
  customer_return: 1,
  supplier_return: -1,
  damaged: -1,
  expired: -1,
  unknown_loss: -1,
  count_correction: 0,
  transfer_in: 1,
  transfer_out: -1,
  opening_balance: 1,
  receipt_correction: 0,
};

export type AdjustableType = keyof typeof ADJUSTMENT_PERMISSIONS;

/** What the stock page's form records. Waste is left to its own page, which asks for the date. */
export function adjustableTypes(can: (permission: string) => boolean): AdjustableType[] {
  return (Object.keys(ADJUSTMENT_PERMISSIONS) as AdjustableType[]).filter((t) => ADJUSTMENT_PERMISSIONS[t] === "stock.adjust" && can(ADJUSTMENT_PERMISSIONS[t]));
}
