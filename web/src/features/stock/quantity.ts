import { MAX_DELTA, SIGNS, type MovementType } from "./permissions";

export type QuantityError = "invalid" | "decimals" | "zero" | "tooLarge";
export type QuantityResult = { ok: true; delta: number } | { ok: false; error: QuantityError };

const FORMAT = /^(-)?(\d+)(?:\.(\d*))?$/;

/**
 * Turns what the user typed (pieces, or kilograms for weighed goods) into the signed integer
 * the API expects (pieces, or grams). Works on the decimal string, never on floats, so
 * 1.1 kg is exactly 1100 g. The sign follows the movement type; only a count correction may
 * be typed with its own leading "-".
 */
export function parseQuantity(input: string, unitType: "each" | "weight", type: MovementType): QuantityResult {
  const sign = SIGNS[type];
  const m = FORMAT.exec(input.trim());
  if (!m || (m[1] && sign !== 0) || (m[3] !== undefined && m[3] === "")) return { ok: false, error: "invalid" };
  const [, minus, whole, frac = ""] = m;
  const places = unitType === "weight" ? 3 : 0;
  if (frac.length > places) return { ok: false, error: "decimals" };
  const magnitude = BigInt(whole + frac.padEnd(places, "0"));
  if (magnitude === 0n) return { ok: false, error: "zero" };
  if (magnitude > BigInt(MAX_DELTA)) return { ok: false, error: "tooLarge" };
  const negative = sign === -1 || (sign === 0 && Boolean(minus));
  return { ok: true, delta: negative ? -Number(magnitude) : Number(magnitude) };
}
