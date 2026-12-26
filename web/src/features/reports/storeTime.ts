/** The store's wall clock, from its IANA timezone and business-day cut-off. Never the browser's zone. */

const pad = (n: number, w = 2) => String(n).padStart(w, "0");

type Wall = { y: number; mo: number; d: number; h: number; mi: number; s: number };

function wallParts(at: Date, timezone: string): Wall {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: timezone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
    hour: "numeric", minute: "numeric", second: "numeric",
  }).formatToParts(at);
  const get = (type: string) => Number(parts.find((p) => p.type === type)?.value);
  return { y: get("year"), mo: get("month"), d: get("day"), h: get("hour"), mi: get("minute"), s: get("second") };
}

/** Minutes east of UTC that `timezone` is at, at the instant `at`. */
function offsetMinutes(at: Date, timezone: string): number {
  const w = wallParts(at, timezone);
  const asUtc = Date.UTC(w.y, w.mo - 1, w.d, w.h, w.mi, w.s);
  return Math.round((asUtc - Math.floor(at.getTime() / 1000) * 1000) / 60000);
}

function formatOffset(minutes: number): string {
  const abs = Math.abs(minutes);
  return `${minutes < 0 ? "-" : "+"}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

const LOCAL = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/;

/**
 * "2026-12-20T09:30" typed as the store's local time -> ISO 8601 with the store's UTC offset on
 * that date (DST-correct), e.g. "2026-12-20T09:30:00+03:00". Null if it is not a date-time.
 */
export function storeLocalToIso(value: string, timezone: string): string | null {
  const m = LOCAL.exec(value);
  if (!m) return null;
  const [y, mo, d, h, mi] = m.slice(1).map(Number);
  const naive = Date.UTC(y, mo - 1, d, h, mi);
  if (new Date(naive).getUTCMonth() !== mo - 1 || h > 23 || mi > 59) return null;
  // Two passes settle the offset around a DST change.
  let offset = offsetMinutes(new Date(naive), timezone);
  offset = offsetMinutes(new Date(naive - offset * 60000), timezone);
  return `${pad(y, 4)}-${pad(mo)}-${pad(d)}T${pad(h)}:${pad(mi)}:00${formatOffset(offset)}`;
}

/** The instant as the store's local "YYYY-MM-DDTHH:mm" (for a datetime-local input). */
export function storeLocalInput(at: Date, timezone: string): string {
  const w = wallParts(at, timezone);
  return `${pad(w.y, 4)}-${pad(w.mo)}-${pad(w.d)}T${pad(w.h)}:${pad(w.mi)}`;
}

/**
 * The business day `at` falls in: the store's local date, or the day before while the local time
 * is earlier than the cut-off ("HH:MM"). Mirrors the server's rule; the server stays the authority.
 */
export function businessDayAt(at: Date, timezone: string, cutoff: string = "04:00"): string {
  const w = wallParts(at, timezone);
  const [ch, cm] = cutoff.split(":").map(Number);
  let day = Date.UTC(w.y, w.mo - 1, w.d);
  if (w.h * 60 + w.mi < ch * 60 + (cm || 0)) day -= 86_400_000;
  const dt = new Date(day);
  return `${pad(dt.getUTCFullYear(), 4)}-${pad(dt.getUTCMonth() + 1)}-${pad(dt.getUTCDate())}`;
}
