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

/** Arabic-Indic and Persian digits and the Arabic decimal separator, as plain ASCII. */
export function toAscii(input: string): string {
  return input
    .replace(/[\u0660-\u0669]/g, (c) => String(c.charCodeAt(0) - 0x0660))
    .replace(/[\u06f0-\u06f9]/g, (c) => String(c.charCodeAt(0) - 0x06f0))
    .replace(/\u066b/g, ".");
}

/**
 * Parses an amount typed in major units ("0.25") into integer minor units (25) for the store's
 * currency exponent. Returns null for anything not exactly representable: signs, thousands
 * separators, too many decimals, or beyond the safe-integer range.
 */
export function parseMoney(text: string, exponent: number): number | null {
  const m = /^([0-9]+)(?:\.([0-9]+))?$/.exec(toAscii(text.trim()));
  if (!m) return null;
  const frac = m[2] ?? "";
  if (frac.length > exponent) return null;
  const minor = Number(m[1] + frac.padEnd(exponent, "0"));
  return Number.isSafeInteger(minor) ? minor : null;
}

/** The inverse of parseMoney: integer minor units as a plain major-unit string ("25" -> "0.25"). */
export function formatMajor(minor: number, exponent: number): string {
  if (exponent === 0) return String(minor);
  const s = String(minor).padStart(exponent + 1, "0");
  return `${s.slice(0, -exponent)}.${s.slice(-exponent)}`;
}

/** An amount as the shelf shows it, in the store's own number of decimals (no grouping). */
export function amountExample(exponent: number): string {
  return ({ 0: "1500", 2: "12.50", 3: "1.250" } as Record<number, string>)[exponent] ?? "12.50";
}

/** A calendar day ("2026-12-21") that belongs to no timezone. */
export function formatDay(day: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" }).format(new Date(`${day}T00:00:00Z`));
}

/** An instant as date and time in the given IANA timezone (the store's), never the browser's. */
export function formatDateTime(iso: string, locale: string, timezone: string): string {
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short", timeZone: timezone }).format(
    new Date(iso),
  );
}
