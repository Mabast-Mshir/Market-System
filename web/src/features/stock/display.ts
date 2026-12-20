import { formatQuantity } from "../../lib/format";
import type { UnitType } from "../products/types";

/** Quantities travel as integers in pieces or grams; formatQuantity wants kilograms. */
export function displayQuantity(q: number, unitType: UnitType, locale: string): string {
  return formatQuantity(unitType === "weight" ? q / 1000 : q, unitType, locale);
}
