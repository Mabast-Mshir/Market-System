import type { Offer, Supplier, Supply } from "./types";

export const supplier = (over: Partial<Supplier> = {}): Supplier => ({
  id: "v1", code: "ACME", name: "Acme Foods", contact_name: "Sara", phone: "+9647700000001", email: "sara@acme.test",
  address: null, notes: null, lead_time_days: 2, active: true,
  created_at: "2026-12-18T10:00:00Z", updated_at: "2026-12-18T10:00:00Z", ...over,
});

export const offer = (over: Partial<Offer> = {}): Offer => ({
  supplier_id: "v1", supplier_code: "ACME", supplier_name: "Acme Foods", supplier_active: true,
  product_id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, unit_type: "each",
  supplier_sku: "AC-1", pack_size: 24, pack_cost_minor: 1000, unit_cost_micro: 41_666_667,
  case_barcode: "15000000000010", is_preferred: true, updated_at: "2026-12-18T10:00:00Z", ...over,
});

export const supply = (over: Partial<Supply> = {}): Supply => ({
  product_id: "p1", track_expiry: null, tracks_expiry: false, levels: null,
  preferred_supplier_id: "v1", suppliers: [offer()], ...over,
});
