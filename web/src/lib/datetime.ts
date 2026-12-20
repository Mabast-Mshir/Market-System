const pad = (n: number, w = 2) => String(n).padStart(w, "0");

/**
 * Converts a `datetime-local` value ("2026-12-20T09:30") to ISO 8601 carrying the browser's
 * UTC offset ("2026-12-20T09:30:00+03:00"), so the server reads the wall-clock time the user
 * typed. An empty value (or one that is not a date) becomes null.
 */
export function localInputToIso(value: string): string | null {
  if (value === "") return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  const offset = -d.getTimezoneOffset();
  const sign = offset < 0 ? "-" : "+";
  const abs = Math.abs(offset);
  return (
    `${pad(d.getFullYear(), 4)}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` +
    `T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` +
    `${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`
  );
}
