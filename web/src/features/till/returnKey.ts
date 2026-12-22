/**
 * The idempotency key of the return being sent, kept outside the screen. The same request (sale or
 * no-receipt, lines, method, reason) after a close or remount reuses the key, so a refund whose
 * outcome was unknown cannot be paid twice. Cleared on success; a different request gets a new key.
 */
let slot: { sig: string; key: string; unknown: boolean } | null = null;

export function returnKey(sig: string): string {
  if (slot?.sig !== sig) slot = { sig, key: crypto.randomUUID(), unknown: false };
  return slot.key;
}

/** The refund may have been paid: keep its key even across a sign-out (see clearKeys.ts). */
export function markReturnUnknown(): void {
  if (slot) slot.unknown = true;
}

/** Forget the key; with keepUnknown, one whose outcome is still unknown is kept. */
export function clearReturnKey(opts: { keepUnknown?: boolean } = {}): void {
  if (!(opts.keepUnknown && slot?.unknown)) slot = null;
}
