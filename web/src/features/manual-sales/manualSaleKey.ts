/**
 * The idempotency key of the manual sale being entered, kept outside the page. The same form
 * content (signature) after a retry, a remount or an unknown outcome reuses the key, so the slip
 * cannot be recorded twice. Dropped on success; changed content gets a new key.
 */
let slot: { sig: string; key: string } | null = null;

export function manualSaleKey(sig: string): string {
  if (slot?.sig !== sig) slot = { sig, key: crypto.randomUUID() };
  return slot.key;
}

export function dropManualSaleKey(): void {
  slot = null;
}
