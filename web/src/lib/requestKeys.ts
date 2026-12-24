/**
 * Idempotency keys of requests that must never be recorded twice, kept outside the page: the same
 * request (`sig`) sent again reuses its key until the server has answered it. One key per
 * request, so an unsure one is not forgotten when another is sent.
 */
export interface RequestKeys {
  /** The key to send with. Until it is settled, the request may have been recorded. */
  send(sig: string): string;
  /** The server recorded it: the same entry is a new request from now on. */
  recorded(sig: string): void;
  /** The server refused this attempt. The key stays if an earlier attempt was never answered: a
   *  refusal (signed out, say) does not tell what became of that one. */
  refused(sig: string): void;
  /** No answer: it may have been recorded. */
  unanswered(sig: string): void;
  /** Whether the request may have been recorded: it is being sent, or was never answered. */
  isUnknown(sig: string): boolean;
  /** Forget the keys; with keepUnknown, those being sent or never answered are kept. */
  clear(opts?: { keepUnknown?: boolean }): void;
}

export function requestKeys(): RequestKeys {
  const slots = new Map<string, { key: string; sending: number; unknown: boolean }>();
  return {
    send(sig) {
      let slot = slots.get(sig);
      if (!slot) slots.set(sig, (slot = { key: crypto.randomUUID(), sending: 0, unknown: false }));
      slot.sending += 1;
      return slot.key;
    },
    recorded(sig) {
      slots.delete(sig);
    },
    refused(sig) {
      const slot = slots.get(sig);
      if (!slot) return;
      slot.sending -= 1;
      if (!slot.unknown && slot.sending <= 0) slots.delete(sig);
    },
    unanswered(sig) {
      const slot = slots.get(sig);
      if (!slot) return;
      slot.sending -= 1;
      slot.unknown = true;
    },
    isUnknown(sig) {
      const slot = slots.get(sig);
      return slot !== undefined && (slot.unknown || slot.sending > 0);
    },
    clear({ keepUnknown = false } = {}) {
      for (const sig of [...slots.keys()]) if (!(keepUnknown && this.isUnknown(sig))) slots.delete(sig);
    },
  };
}
