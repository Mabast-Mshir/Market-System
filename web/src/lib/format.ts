/**
 * Formats an amount held as integer minor units (e.g. cents). Amounts travel as JSON
 * numbers, so they are exact only up to Number.MAX_SAFE_INTEGER (2^53 - 1).
 */
export function formatMoney(minor: number, exponent: number, currency: string, locale: string): string {
  if (!Number.isInteger(minor)) throw new RangeError(`minor units must be an integer, got ${minor}`);
  const sign = minor < 0 ? "-" : "";
  const abs = Math.abs(minor);
  // Split in integers so the decimal point is placed exactly, then format the digits as a string.
  const factor = 10 ** exponent;
  const whole = Math.floor(abs / factor);
  const frac = abs % factor;
  const digits = exponent === 0 ? `${whole}` : `${whole}.${String(frac).padStart(exponent, "0")}`;
  return new Intl.NumberFormat(locale, {
    style: "currency",
    currency,
    minimumFractionDigits: exponent,
    maximumFractionDigits: exponent,
  }).format(`${sign}${digits}` as unknown as number);
}

export function formatQuantity(q: number, unitType: "each" | "weight", locale: string): string {
  if (unitType === "weight") {
    return new Intl.NumberFormat(locale, {
      style: "unit",
      unit: "kilogram",
      minimumFractionDigits: 3,
      maximumFractionDigits: 3,
    }).format(q);
  }
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(q);
}
