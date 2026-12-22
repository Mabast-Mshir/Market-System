/**
 * Idempotency keys for the drawer actions that move no basket: a cash movement and a no-sale.
 * Kept outside the dialogs (like returnKey.ts), so the same request after a close or remount
 * reuses its key and an outcome that was unknown cannot be recorded twice. Cleared on success;
 * a different request gets a new key.
 */
type Slot = { sig: string; key: string; unknown: boolean } | null;
let cash: Slot = null;
let noSale: Slot = null;

function keyIn(slot: Slot, sig: string): { slot: Slot; key: string } {
  const next = slot?.sig === sig ? slot : { sig, key: crypto.randomUUID(), unknown: false };
  return { slot: next, key: next.key };
}

export function cashMovementKey(sig: string): string {
  const r = keyIn(cash, sig);
  cash = r.slot;
  return r.key;
}

/** The request may have been recorded: keep its key even across a sign-out (see clearKeys.ts). */
export function markCashMovementUnknown(): void {
  if (cash) cash.unknown = true;
}

/** Forget the key; with keepUnknown, one whose outcome is still unknown is kept. */
export function clearCashMovementKey(opts: { keepUnknown?: boolean } = {}): void {
  if (!(opts.keepUnknown && cash?.unknown)) cash = null;
}

export function noSaleKey(sig: string): string {
  const r = keyIn(noSale, sig);
  noSale = r.slot;
  return r.key;
}

export function markNoSaleUnknown(): void {
  if (noSale) noSale.unknown = true;
}

export function clearNoSaleKey(opts: { keepUnknown?: boolean } = {}): void {
  if (!(opts.keepUnknown && noSale?.unknown)) noSale = null;
}
