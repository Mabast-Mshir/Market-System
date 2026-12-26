import type { components } from "../../api/schema";

type Schemas = components["schemas"];

export type Product = Schemas["ProductOut"];
export type ProductPage = Schemas["ProductPageOut"];
export type UnitType = Product["unit_type"];
export type ProductStatus = Product["status"];
export type Category = Schemas["CategoryOut"];

/** Shapes of the price and tax class routes (they return plain dicts, so not in schema.ts). */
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
