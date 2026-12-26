import type { Order, OrderLine, Suggestion } from "./types";

export const orderLine = (over: Partial<OrderLine> = {}): OrderLine => ({
  id: "l1", product_id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, unit_type: "each", discontinued: false,
  supplier_sku: "AC-1", pack_size: 12, packs: 3, quantity: 36, quantity_received: 0, pack_cost_minor: 600, ...over,
});

export const rice = (over: Partial<OrderLine> = {}): OrderLine =>
  orderLine({
    id: "l2", product_id: "p2", sku: "RICE1", name: { en: "Rice", ar: "أرز" }, unit_type: "weight", supplier_sku: null,
    pack_size: 5000, packs: 2, quantity: 10_000, pack_cost_minor: 1000, ...over,
  });

export const order = (over: Partial<Order> = {}): Order => ({
  id: "o1", number: "PO-000001", supplier_id: "v1", supplier_code: "ACME", supplier_name: "Acme Foods", supplier_active: true,
  status: "draft", expected_date: "2026-12-28", notes: null, created_at: "2026-12-20T08:00:00Z", updated_at: "2026-12-20T08:00:00Z",
  sent_at: null, closed_at: null, closed_short: false, cancelled_at: null,
  lines: [orderLine(), rice()], left_out: [], total_cost_minor: 3800, ...over,
});

export const suggestion = (over: Partial<Suggestion> = {}): Suggestion => ({
  product_id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, unit_type: "each", supplier_id: "v1", pack_size: 12, packs: 3,
  capped: false, lead_time_days: 2, balance: 12, on_order: 24, in_draft: 0, drafts: [], min_level: 10, reorder_level: 40,
  sold: 168, sales_days: 28, cover_days: 7, suggested_at: "2026-12-20T05:00:00Z", ...over,
});
