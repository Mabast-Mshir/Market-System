import type { components } from "../../api/schema";

type Body = components["schemas"]["ManualSaleBody"];

/**
 * The idempotency key of the manual sale being entered: one per form, not per content, kept
 * outside the page so a remount keeps it. The server replays by key alone, so a key must never
 * go out with a different body: after an unknown outcome the exact body is parked here and only
 * that body is resent. Both are dropped on success or on a definite error.
 */
let slot: { key: string; pending: Body | null } | null = null;

export function manualSaleKey(): string {
  if (!slot) slot = { key: crypto.randomUUID(), pending: null };
  return slot.key;
}

/** The body whose outcome is unknown (it carries the key), or null. */
export function pendingManualSale(): Body | null {
  return slot?.pending ?? null;
}

export function parkManualSale(body: Body): void {
  if (slot) slot.pending = body;
}

/** Forget the key; with keepUnknown, a parked body (outcome unknown) and its key are kept. */
export function dropManualSaleKey(opts: { keepUnknown?: boolean } = {}): void {
  if (!(opts.keepUnknown && slot?.pending)) slot = null;
}
