/**
 * The idempotency keys of stock adjustments being sent, kept outside the form: the same adjustment
 * (product, type, quantity, reason) sent again after an unanswered request reuses its key, so it
 * cannot be recorded twice. One per request, so an unsure one is not forgotten when another is
 * sent. Dropped once the server answers.
 */
const slots = new Map<string, { key: string; unknown: boolean }>();

export function stockAdjustKey(sig: string): string {
  let slot = slots.get(sig);
  if (!slot) slots.set(sig, (slot = { key: crypto.randomUUID(), unknown: false }));
  return slot.key;
}

export function dropStockAdjustKey(sig: string): void {
  slots.delete(sig);
}

/** The adjustment may have been recorded: keep its key even across a sign-out (see clearKeys.ts). */
export function markStockAdjustUnknown(sig: string): void {
  const slot = slots.get(sig);
  if (slot) slot.unknown = true;
}

/** Forget the keys; with keepUnknown, those whose outcome is still unknown are kept. */
export function clearStockAdjustKeys(opts: { keepUnknown?: boolean } = {}): void {
  for (const [sig, slot] of slots) if (!(opts.keepUnknown && slot.unknown)) slots.delete(sig);
}
