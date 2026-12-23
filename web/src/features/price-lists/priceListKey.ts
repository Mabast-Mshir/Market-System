/**
 * The batch id of the price list being scheduled: one per checked file, kept outside the page
 * so that any retry, also after leaving and picking the same file again, reuses it. The server
 * replays a list it already stored under that id. Dropped on success or a definite refusal.
 */
let slot: { content: string; batchId: string; unknown: boolean } | null = null;

export function priceListKey(content: string): string {
  if (slot?.content !== content) slot = { content, batchId: crypto.randomUUID(), unknown: false };
  return slot.batchId;
}

/** The list may have been scheduled: keep its id even across a sign-out (see clearKeys.ts). */
export function markPriceListUnknown(content: string, batchId: string): void {
  slot = { content, batchId, unknown: true };
}

export function isPriceListUnknown(content: string): boolean {
  return slot?.content === content && slot.unknown;
}

/** Forget the id; with keepUnknown, one whose outcome is still unknown is kept. */
export function clearPriceListKey(opts: { keepUnknown?: boolean } = {}): void {
  if (!(opts.keepUnknown && slot?.unknown)) slot = null;
}
