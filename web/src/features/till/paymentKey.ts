/**
 * One idempotency key per basket, kept outside the payment screen so that closing and reopening
 * it (or any retry) reuses the key. It is dropped on success; a different basket gets a new one.
 */
let slot: { basketId: string; key: string } | null = null;

export function paymentKey(basketId: string): string {
  if (slot?.basketId !== basketId) slot = { basketId, key: crypto.randomUUID() };
  return slot.key;
}

export function dropPaymentKey(basketId: string): void {
  if (slot?.basketId === basketId) slot = null;
}

/** For tests. */
export function resetPaymentKey(): void {
  slot = null;
}
