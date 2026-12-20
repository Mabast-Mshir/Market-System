import type { UnitType } from "../products/types";

/** Shapes of the stock routes (plain dicts, so not in schema.ts). */
export type Balance = {
  product_id: string;
  sku: string;
  name: string;
  unit_type: UnitType;
  unit: "piece" | "g";
  quantity: number;
};
export type BalancePage = { items: Balance[]; next_cursor: string | null };

export type Movement = {
  id: string;
  product_id: string;
  movement_type: string;
  quantity_delta: number;
  reason: string | null;
  reference_type: string | null;
  reference_id: string | null;
  created_by: string | null;
  created_by_username: string | null;
  occurred_at: string;
};
export type MovementPage = { items: Movement[]; next_cursor: string | null };
