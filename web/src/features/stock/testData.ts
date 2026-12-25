import type { Expiring } from "./expiry";

export const expiring = (over: Partial<Expiring> = {}): Expiring => ({
  batch_id: "b1", product_id: "p1", sku: "YOG1", name: { en: "Yogurt", ar: "لبن" }, unit_type: "each", lot_code: "L1",
  expiry_date: "2026-12-26", days_left: 1, quantity_remaining: 8, value_minor: 400, ...over,
});
