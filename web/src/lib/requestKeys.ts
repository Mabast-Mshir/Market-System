import { useEffect, useRef, useState } from "react";

/**
 * Idempotency keys of requests that must never be recorded twice, kept outside the page: the same
 * request (`sig`) sent again reuses its key until the server has answered it. One key per
 * request, so an unsure one is not forgotten when another is sent. In the back office `sig` names
 * the store too. A later identical entry meets an unsure key once: the server answers what it
 * recorded then, and the form says so (alreadyRecorded.ts).
 *
 * Two forms may send one request at once (the page was opened again while it was being sent), so
 * settling names the `key` it was sent with; left out, it is the slot's.
 */
export interface RequestKeys {
  /** The key to send with: `held` if the form already sent this request with one. Until it is
   *  settled, the request may have been recorded. */
  send(sig: string, held?: string): string;
  /** The server recorded it: the same entry is a new request from now on. */
  recorded(sig: string, key?: string): void;
  /** The server refused this attempt. The key stays if another attempt was never answered: a
   *  refusal (signed out, say) does not tell what became of that one. Returns whether it stays. */
  refused(sig: string, key?: string): boolean;
  /** No answer: it may have been recorded. */
  unanswered(sig: string, key?: string): void;
  isSending(sig: string): boolean;
  /** Whether the request may have been recorded: it is being sent, or was never answered. */
  isUnknown(sig: string): boolean;
  /** Forget the keys; with keepUnknown, those being sent or never answered are kept. */
  clear(opts?: { keepUnknown?: boolean }): void;
}

export function requestKeys(): RequestKeys {
  const slots = new Map<string, { key: string; sending: number; unknown: boolean }>();
  /** The slot, one attempt fewer; none if another key took its place. */
  function settle(sig: string, key?: string) {
    const slot = slots.get(sig);
    if (!slot || (key !== undefined && slot.key !== key)) return undefined;
    slot.sending -= 1;
    return slot;
  }
  const isSending = (sig: string) => (slots.get(sig)?.sending ?? 0) > 0;
  const isUnknown = (sig: string) => isSending(sig) || slots.get(sig)?.unknown === true;
  return {
    send(sig, held) {
      let slot = slots.get(sig);
      if (!slot) {
        slot = { key: held ?? crypto.randomUUID(), sending: 0, unknown: held !== undefined };
        slots.set(sig, slot);
      }
      if (held !== undefined && slot.key !== held) return held;
      slot.sending += 1;
      return slot.key;
    },
    recorded(sig, key) {
      const slot = settle(sig, key);
      if (!slot) return;
      if (slot.sending > 0) slot.unknown = true; // whoever else sends it has yet to hear so
      else slots.delete(sig);
    },
    refused(sig, key) {
      const slot = settle(sig, key);
      if (slot && !slot.unknown && slot.sending <= 0) slots.delete(sig);
      return slots.has(sig);
    },
    unanswered(sig, key) {
      const slot = settle(sig, key);
      if (slot) slot.unknown = true;
    },
    isSending,
    isUnknown,
    clear({ keepUnknown = false } = {}) {
      for (const sig of [...slots.keys()]) if (!(keepUnknown && isUnknown(sig))) slots.delete(sig);
    },
  };
}

export type FormKeys = Pick<RequestKeys, "recorded" | "unanswered"> & {
  send(sig: string): string;
  refused(sig: string): void;
};

/**
 * One form's use of `keys`. The form holds the key of a request it got no final answer to, so its
 * Retry goes out under that key even when another form's answer has settled the slot meanwhile.
 * An answer that finds the form gone was seen by nobody: the key is kept, and the same entry
 * typed again is answered as already recorded.
 */
export function useFormKeys(keys: RequestKeys): FormKeys {
  const open = useRef(true);
  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);
  const [form] = useState<FormKeys>(() => {
    const held = new Map<string, string>();
    return {
      send(sig) {
        const key = keys.send(sig, held.get(sig));
        held.set(sig, key);
        return key;
      },
      recorded(sig) {
        if (open.current) keys.recorded(sig, held.get(sig));
        else keys.unanswered(sig, held.get(sig));
        held.delete(sig);
      },
      unanswered(sig) {
        keys.unanswered(sig, held.get(sig));
      },
      refused(sig) {
        if (!keys.refused(sig, held.get(sig))) held.delete(sig);
      },
    };
  });
  return form;
}
