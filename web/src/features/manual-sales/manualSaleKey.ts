import type { components } from "../../api/schema";
import { requestKeys } from "../../lib/requestKeys";

type Body = components["schemas"]["ManualSaleBody"];
export type ManualSale = Omit<Body, "idempotency_key">;

/**
 * Manual sales being sent, kept outside the page so that a remount or a sign-out keeps them. The
 * server replays by key alone, so a key never goes out with a different body: there is one key
 * per content, and while its outcome is unknown the exact content is parked for Retry.
 */
const keys = requestKeys();
const sigOf = (sale: ManualSale) => JSON.stringify(sale);
let parked: ManualSale | null = null;

/** The sale whose outcome is unknown, or null. */
export function pendingManualSale(): ManualSale | null {
  return parked;
}

export function sendManualSale(sale: ManualSale): Body {
  parked = sale; // it may be recorded from now on
  return { ...sale, idempotency_key: keys.send(sigOf(sale)) };
}

export function manualSaleRecorded(sale: ManualSale): void {
  keys.recorded(sigOf(sale));
  parked = null;
}

export function manualSaleUnanswered(sale: ManualSale): void {
  keys.unanswered(sigOf(sale));
}

/**
 * This attempt was refused. The form opens again, except after an unanswered attempt that a
 * signed-out or forbidden retry says nothing about (`access`): then only Retry makes sense. In
 * either case the same content keeps the key of an unanswered attempt.
 */
export function manualSaleRefused(sale: ManualSale, { access }: { access: boolean }): void {
  keys.refused(sigOf(sale));
  if (!(access && keys.isUnknown(sigOf(sale)))) parked = null;
}

/** Forget everything; with keepUnknown, what may have been recorded is kept. */
export function clearManualSales(opts: { keepUnknown?: boolean } = {}): void {
  keys.clear(opts);
  if (parked && !keys.isUnknown(sigOf(parked))) parked = null;
}
