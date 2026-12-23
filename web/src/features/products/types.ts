export type UnitType = "each" | "weight";
export type ProductStatus = "active" | "discontinued";

/** Shapes of the catalogue and price routes (they return plain dicts, so not in schema.ts). */
export type Product = {
  id: string;
  sku: string;
  name: Record<string, string>;
  brand: string | null;
  plu: string | null;
  category_id: string | null;
  unit_type: UnitType;
  tax_class_code: string;
  status: ProductStatus;
  barcodes: string[];
  current_price_minor: number | null;
};

export type ProductPage = { items: Product[]; next_cursor: string | null };
export type Category = { id: string; parent_id: string | null; name: Record<string, string> };
export type TaxClass = { code: string; name: string };

export type Price = {
  id: string;
  amount_minor: number;
  effective_from: string;
  effective_to: string | null;
  created_at: string;
  created_by_username: string | null;
  cancelled_at: string | null;
};
export type Prices = { current: Price | null; history: Price[] };

/** The name to show for a product: the store's locale, else any name it has. */
export function displayName(name: Record<string, string>, locale: string): string {
  return name[locale] ?? Object.values(name)[0] ?? "";
}

/** "Food › Dairy": a category with its parents. */
export function categoryLabel(c: Category, byId: Map<string, Category>, locale: string): string {
  const path: string[] = [];
  for (let cur: Category | undefined = c; cur; cur = cur.parent_id ? byId.get(cur.parent_id) : undefined) {
    path.unshift(displayName(cur.name, locale));
  }
  return path.join(" › ");
}
