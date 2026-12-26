import type { Count, Entry, ReviewLine } from "./types";

export const count = (over: Partial<Count> = {}): Count => ({
  id: "c1", number: "SC-000001", scope: "all", category_id: null, category_name: null, status: "open", version: 1,
  created_by_id: "u2", created_by_name: "Omar", created_at: "2026-12-25T08:00:00Z", posted_by_id: null, posted_by_name: null,
  posted_at: null, progress: null, ...over,
});

export const entry = (over: Partial<Entry> = {}): Entry => ({
  id: "e1", product_id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, unit_type: "each", area: "shelf", quantity: 12,
  counted_by_id: "u2", counted_by_name: "Omar", counted_at: "2026-12-25T09:00:00Z", replaced_at: null, not_found: null, ...over,
});

export const reviewLine = (over: Partial<ReviewLine> = {}): ReviewLine => ({
  product_id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, unit_type: "each", counted: 7, expected: 10, records_changed: 0,
  difference: -3, unit_cost_micro: 50_000_000, value_minor: -150, late_seconds: 0, result: null, error: null, ...over,
});
