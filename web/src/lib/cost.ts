import i18next from "i18next";
import type { UnitType } from "../features/products/types";
import { formatMoney } from "./format";

const MICRO = 1_000_000n;

/** Division of a non-negative number, rounded to nearest with halves up (checkout/rules.py). */
const divideRound = (n: bigint, d: bigint) => (2n * n + d) / (2n * d);

/** The cost of one piece or gram, in millionths of a minor unit, as stock/costing.py has it. */
export function unitCostMicro(packCostMinor: number, packSize: number): number {
  return Number(divideRound(BigInt(packCostMinor) * MICRO, BigInt(packSize)));
}

/**
 * A unit cost as people compare it: of one piece, or of one kilogram for weighed goods. Two more
 * decimals than the currency has, unless they are zero: a piece out of a pack rarely costs a
 * whole number of cents.
 */
export function formatUnitCost(
  micro: number,
  unitType: UnitType,
  store: { currency_code: string; currency_exponent: number },
  locale: string,
): string {
  const units = unitType === "weight" ? 1000n : 1n;
  const hundredths = divideRound(BigInt(micro) * units * 100n, MICRO);
  const { currency_code: currency, currency_exponent: exponent } = store;
  if (hundredths === 0n && micro > 0) {
    return i18next.t("supply.lessThan", { amount: formatMoney(1, exponent + 2, currency, locale) });
  }
  return hundredths % 100n === 0n
    ? formatMoney(Number(hundredths / 100n), exponent, currency, locale)
    : formatMoney(Number(hundredths), exponent + 2, currency, locale);
}
