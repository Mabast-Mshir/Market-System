/** A moment on this phone, to be told later how long ago it was. It can be stored. */
export type Moment = {
  /** By the time of day, which someone may set. */
  at: number;
  /** By the page's own clock, which cannot be set, but may stand still while the phone sleeps. */
  own: number;
  /** The page it belongs to: after a reload its clock begins anew. */
  page: string;
  /** How often the page had been out of sight by then. */
  hidden: number;
};

const PAGE = crypto.randomUUID();
/** The two clocks may disagree by so much before one of them must be wrong. */
const DOUBT_MS = 2 * 60_000;
let hidden = 0;
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "hidden") hidden += 1;
});

export const momentNow = (): Moment => ({ at: Date.now(), own: performance.now(), page: PAGE, hidden });

/**
 * How long ago it was, in milliseconds. While the page was in sight all along, the phone did not
 * sleep: if the clocks disagree, the time of day was changed. Otherwise the page's clock may have
 * stood still, so the longer one counts; and after a reload there is only the time of day.
 */
export function msSince(then: Moment): number {
  const day = Date.now() - then.at;
  if (then.page !== PAGE) return Math.max(day, 0);
  const own = performance.now() - then.own;
  if (then.hidden === hidden && Math.abs(day - own) > DOUBT_MS) return own;
  return Math.max(day, own, 0);
}
