import { toAscii } from "../../lib/format";

export const MAX_GRAMS = 100_000;
export const MAX_EACH = 9_999;

/**
 * Kilograms typed by the cashier ("1.25") as integer grams (1250), with no floating point.
 * Returns null unless it is a plain decimal with at most 3 decimals between 1 g and 100 kg.
 */
export function parseKgToGrams(text: string): number | null {
  const grams = parseKgUnbounded(text);
  return grams !== null && grams >= 1 && grams <= MAX_GRAMS ? grams : null;
}

/** Like parseKgToGrams but accepts 0 and anything above 100 kg (for the "lower than before" check). */
export function parseKgUnbounded(text: string): number | null {
  const m = /^([0-9]+)(?:\.([0-9]{1,3}))?$/.exec(toAscii(text.trim()));
  if (!m) return null;
  const grams = Number(m[1]) * 1000 + Number((m[2] ?? "").padEnd(3, "0"));
  return Number.isSafeInteger(grams) ? grams : null;
}

/** A whole count of items ("12") between 1 and 9,999, or null. */
export function parseCount(text: string): number | null {
  if (!/^[0-9]{1,5}$/.test(text.trim())) return null;
  const n = Number(text.trim());
  return n >= 1 && n <= MAX_EACH ? n : null;
}
