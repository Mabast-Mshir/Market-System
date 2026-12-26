import { useSyncExternalStore } from "react";
import { ApiError, apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { isUnknownOutcome } from "../../lib/outcome";
import { requestKeys } from "../../lib/requestKeys";

type Body = components["schemas"]["ManualSaleBody"];
export type ManualSale = Omit<Body, "idempotency_key">;
export type RecordedSale = components["schemas"]["ManualSaleOut"];

/**
 * Manual sales being sent, per store, kept outside the page: a page opened again (or after a
 * sign-out) shows the sale still being sent or never answered, and its answer when it comes.
 * The server replays by key alone, so a key never goes out with a different body: there is one key
 * per content, and Retry sends the parked sale with the parked key.
 */
export interface ManualSaleState {
  /** The sale that may have been recorded: only it may be sent. */
  parked: { sale: ManualSale; key: string; unanswered: boolean } | null;
  /** The last answer, until the page has moved on. */
  recorded: RecordedSale | null;
  failure: unknown;
}
const EMPTY: ManualSaleState = { parked: null, recorded: null, failure: null };

const keys = requestKeys();
const states = new Map<string, ManualSaleState>();
const seen = new Set<ManualSaleState>(); // answers a page has shown
const listeners = new Set<() => void>();
const sigOf = (storeId: string, sale: ManualSale) => JSON.stringify([storeId, sale]);

function set(storeId: string, state: ManualSaleState): void {
  seen.delete(manualSaleState(storeId));
  states.set(storeId, state);
  for (const tell of listeners) tell();
}
function subscribe(tell: () => void): () => void {
  listeners.add(tell);
  return () => listeners.delete(tell);
}

export function manualSaleState(storeId: string): ManualSaleState {
  return states.get(storeId) ?? EMPTY;
}

export function useManualSaleState(storeId: string): ManualSaleState {
  return useSyncExternalStore(subscribe, () => manualSaleState(storeId));
}

/** The answer is on screen: a page opened later starts afresh. */
export function answerSeen(storeId: string): void {
  seen.add(manualSaleState(storeId));
}

export function forgetSeenAnswer(storeId: string): void {
  const state = manualSaleState(storeId);
  if (seen.has(state)) forgetAnswer(storeId);
}

export function forgetAnswer(storeId: string): void {
  set(storeId, { ...manualSaleState(storeId), recorded: null, failure: null });
}

/** Send a sale, or the parked one again. Never rejects: the state tells what became of it. */
export async function sendManualSale(storeId: string, sale: ManualSale): Promise<void> {
  const sig = sigOf(storeId, sale);
  const before = manualSaleState(storeId).parked;
  const held = before && sigOf(storeId, before.sale) === sig ? before.key : undefined;
  const key = keys.send(sig, held);
  const unanswered = held !== undefined && before!.unanswered;
  set(storeId, { parked: { sale, key, unanswered }, recorded: null, failure: null });
  /** False once another attempt with this key was recorded: what came of this one is known then. */
  const waiting = () => manualSaleState(storeId).parked?.key === key;
  try {
    const recorded = await apiFetch<RecordedSale>("/api/sales/manual", {
      method: "POST",
      json: { ...sale, idempotency_key: key } satisfies Body,
    });
    keys.recorded(sig, key);
    if (waiting()) set(storeId, { parked: null, recorded, failure: null });
  } catch (failure) {
    if (!waiting()) {
      keys.recorded(sig, key);
      return;
    }
    let parked = manualSaleState(storeId).parked;
    if (isUnknownOutcome(failure)) {
      keys.unanswered(sig, key);
      parked = { sale, key, unanswered: true };
    } else {
      // The key recorded another sale: this one never was, and needs a new key.
      const conflict = failure instanceof ApiError && failure.code === "idempotency_conflict";
      if (conflict) keys.recorded(sig, key);
      const kept = !conflict && keys.refused(sig, key);
      // The form opens again, unless another attempt may have been recorded and this answer says
      // nothing about it: that one is still on its way, or this one was turned away at the door.
      const access = failure instanceof ApiError && (failure.status === 401 || failure.status === 403);
      if (!(kept && (access || keys.isSending(sig)))) parked = null;
    }
    set(storeId, { parked, recorded: null, failure });
  }
}

/** Forget everything; with keepUnknown, what may have been recorded and what nobody saw is kept. */
export function clearManualSales(opts: { keepUnknown?: boolean } = {}): void {
  keys.clear(opts);
  for (const storeId of [...states.keys()]) {
    if (opts.keepUnknown) forgetSeenAnswer(storeId);
    else set(storeId, EMPTY);
  }
}
