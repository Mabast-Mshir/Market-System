import type { Difference, Receipt, ReceiptLine } from "./types";

export const receiptLine = (over: Partial<ReceiptLine> = {}): ReceiptLine => {
  const line = {
    id: "g1", version: 1, product_id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, unit_type: "each" as const,
    track_expiry: false, not_ordered: false, quantity: 12, damaged_quantity: 0, pack_size: 12, pack_cost_minor: 600,
    cost_source: "order" as const, cost_missing: false, lot_code: null, expiry_date: null, batch_id: null, ...over,
  };
  const { quantity, pack_size, pack_cost_minor, cost_missing, lot_code, expiry_date, batch_id } = line;
  return { corrections: [], effective: { quantity, pack_size, pack_cost_minor, cost_missing, lot_code, expiry_date, batch_id }, ...line };
};

export const receipt = (over: Partial<Receipt> = {}): Receipt => ({
  id: "r1", number: null, supplier_id: "v1", supplier_code: "ACME", supplier_name: "Acme Foods", order_id: "o1",
  order_number: "PO-000001", supplier_document: null, version: 1, status: "draft", created_by_id: "u2", created_by_name: "Omar",
  created_at: "2026-12-20T08:00:00Z", updated_by_id: "u3", updated_by_name: "Layla", updated_at: "2026-12-20T08:30:00Z",
  posted_at: null, cancelled_at: null, line_count: over.lines?.length ?? 0, lines: [], ...over,
});

export const difference = (over: Partial<Difference> = {}): Difference => ({
  product_id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, unit_type: "each", not_ordered: false,
  ordered: 36, received_before: 0, received_now: 36, damaged: 0, short: 0, over: 0, ...over,
});
