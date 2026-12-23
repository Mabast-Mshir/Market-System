export const promotion = (over: Record<string, unknown> = {}) => ({
  id: "pr1", name: { en: "Milk deal" }, kind: "x_for_price", priority: 5, stackable: false, members_only: false,
  starts_at: "2099-01-01T00:00:00Z", ends_at: "2099-02-01T00:00:00Z", x: 3, y: null, percent_bp: null,
  amount_minor: null, price_minor: 500, min_spend_minor: null, created_by: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z", cancelled_at: null, cancelled_by: null,
  ended_early_at: null, status: "upcoming",
  targets: [{ type: "product", product_id: "p1", sku: "MILK1", name: { en: "Milk" } }],
  summary: { kind: "x_for_price", x: 3, y: null, percent_bp: null, amount_minor: null, price_minor: 500, min_spend_minor: null },
  ...over,
});
