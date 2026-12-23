import type { LabelContent } from "./api";

export const label = (over: Partial<LabelContent> = {}): LabelContent => ({
  product_id: "p1", sku: "MILK1", name: "Milk", unit_type: "each", price_minor: 250,
  unit_price_text_kind: "each", barcode: "4006381333931", promotion: null, member_price_minor: null,
  content_hash: "a".repeat(64), ...over,
});
