import type { Category } from "./types";

/** Mirrors tracks_expiry in stock/batches.py for a product or category with no setting of its
 *  own: what the nearest category with a setting says, from `categoryId` upwards, else no. */
export function inheritedExpiry(categoryId: string | null, byId: Map<string, Category>): boolean {
  const seen = new Set<string>();
  for (let id = categoryId; id !== null && !seen.has(id); ) {
    seen.add(id);
    const category = byId.get(id);
    if (!category) break;
    if (category.track_expiry !== null) return category.track_expiry;
    id = category.parent_id;
  }
  return false;
}

export type ExpiryChoice = "inherit" | "yes" | "no";
export const choiceOf = (setting: boolean | null): ExpiryChoice => (setting === null ? "inherit" : setting ? "yes" : "no");
export const settingOf = (choice: ExpiryChoice): boolean | null => (choice === "inherit" ? null : choice === "yes");
