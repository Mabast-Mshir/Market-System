/** Pure helpers for the payment and refund screens. Nothing here is authoritative: the server settles. */

const SEPARATED_DIGITS = /[0-9](?:[\s./-]*[0-9])*/g;

function luhn(digits: string): boolean {
  let sum = 0;
  for (let i = 0; i < digits.length; i++) {
    let d = Number(digits[digits.length - 1 - i]);
    if (i % 2 === 1) {
      d *= 2;
      if (d > 9) d -= 9;
    }
    sum += d;
  }
  return sum % 10 === 0;
}

/**
 * True if the text holds a card-number-like run: 13 to 19 digits that pass Luhn, with spaces,
 * dots, slashes and dashes allowed between digits (the server's detector). Such a reference is
 * never sent.
 */
export function looksLikeCardNumber(text: string): boolean {
  for (const run of text.matchAll(SEPARATED_DIGITS)) {
    const digits = run[0].replace(/[^0-9]/g, "");
    for (let size = 13; size <= 19; size++) {
      for (let start = 0; start + size <= digits.length; start++) {
        if (luhn(digits.slice(start, start + size))) return true;
      }
    }
  }
  return false;
}

/** What a cash drawer takes for `minor`: the nearest multiple of the cash increment, halves up. */
export function cashDue(minor: number, increment: number): number {
  if (increment <= 1) return minor;
  const m = BigInt(minor);
  const inc = BigInt(increment);
  return Number(((2n * m + inc) / (2n * inc)) * inc);
}

const MAX_QUICK = 4;

/** Exact, then up to four round amounts above it: the next multiple of each denomination. */
export function quickAmounts(exact: number, denominations: number[], _increment: number): number[] {
  if (exact <= 0) return [];
  const above = new Set<number>();
  for (const d of denominations) {
    if (!Number.isSafeInteger(d) || d <= 0) continue;
    const next = (Math.floor(exact / d) + 1) * d;
    if (Number.isSafeInteger(next)) above.add(next);
  }
  return [exact, ...[...above].sort((a, b) => a - b).slice(0, MAX_QUICK)];
}

/** The points a points payment of `minor` costs, or null when it is not worth a whole number of
 *  points. Mirrors the server's points_for_amount, in integers only. */
export function pointsFor(minor: number, redeemPoints: number, redeemValueMinor: number): number | null {
  if (minor <= 0) return null;
  const cost = BigInt(minor) * BigInt(redeemPoints);
  const value = BigInt(redeemValueMinor);
  return cost % value === 0n ? Number(cost / value) : null;
}

/** The most `balance` points can pay: whole redemption blocks, never more than `cap`, and
 *  always an amount worth a whole number of points. */
export function maxPointsSpend(balance: number, redeemPoints: number, redeemValueMinor: number, cap: number): number {
  const points = BigInt(redeemPoints);
  const value = BigInt(redeemValueMinor);
  const owned = (BigInt(Math.max(0, balance)) / points) * value;
  const limit = owned < BigInt(Math.max(0, cap)) ? owned : BigInt(Math.max(0, cap));
  let a = value;
  let b = points;
  while (b !== 0n) [a, b] = [b, a % b];
  const step = value / a; // the smallest amount worth a whole number of points
  return Number((limit / step) * step);
}
