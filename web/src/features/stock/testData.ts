import type { Expiring, Undated } from "./expiry";

export const expiring = (over: Partial<Expiring> = {}): Expiring => ({
  batch_id: "b1", product_id: "p1", sku: "YOG1", name: { en: "Yogurt", ar: "لبن" }, unit_type: "each", lot_code: "L1",
  expiry_date: "2026-12-26", days_left: 1, quantity_remaining: 8, value_minor: 400, ...over,
});

export const undatedGoods = (over: Partial<Undated> = {}): Undated => ({
  product_id: "p7", sku: "KEF1", name: { en: "Kefir", ar: "كفير" }, unit_type: "each", quantity: 4, being_counted: false, value_minor: 200, ...over,
});
