/**
 * The idempotency key of the return being sent, kept outside the screen. The same request (sale or
 * no-receipt, lines, method, reason) after a close or remount reuses the key, so a refund whose
 * outcome was unknown cannot be paid twice. Cleared on success; a different request gets a new key.
 */
let slot: { sig: string; key: string } | null = null;

export function returnKey(sig: string): string {
  if (slot?.sig !== sig) slot = { sig, key: crypto.randomUUID() };
  return slot.key;
}

export function clearReturnKey(): void {
  slot = null;
}
