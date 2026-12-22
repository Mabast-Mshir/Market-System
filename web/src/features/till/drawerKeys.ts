/**
 * Idempotency keys for the drawer actions that move no basket: a cash movement and a no-sale.
 * Kept outside the dialogs (like returnKey.ts), so the same request after a close or remount
 * reuses its key and an outcome that was unknown cannot be recorded twice. Cleared on success;
 * a different request gets a new key.
 */
type Slot = { sig: string; key: string } | null;
let cash: Slot = null;
let noSale: Slot = null;

function keyIn(slot: Slot, sig: string): { slot: Slot; key: string } {
  const next = slot?.sig === sig ? slot : { sig, key: crypto.randomUUID() };
  return { slot: next, key: next.key };
}

export function cashMovementKey(sig: string): string {
  const r = keyIn(cash, sig);
  cash = r.slot;
  return r.key;
}

export function clearCashMovementKey(): void {
  cash = null;
}

export function noSaleKey(sig: string): string {
  const r = keyIn(noSale, sig);
  noSale = r.slot;
  return r.key;
}

export function clearNoSaleKey(): void {
  noSale = null;
}
