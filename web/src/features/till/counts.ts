/** The value of a count per denomination, in minor units, using integers only; null if unsafe. */
export function countsTotal(denominations: number[], counts: Record<number, string>): number | null {
  let total = 0;
  for (const d of denominations) {
    const text = counts[d] ?? "";
    const n = text === "" ? 0 : Number(text);
    if (!Number.isInteger(n) || n < 0) return null;
    total += d * n;
    if (!Number.isSafeInteger(total)) return null;
  }
  return total;
}

/** The request body's counts: every configured denomination, empty meaning none. */
export function countsBody(denominations: number[], counts: Record<number, string>): Record<string, number> {
  return Object.fromEntries(denominations.map((d) => [String(d), counts[d] ? Number(counts[d]) : 0]));
}
