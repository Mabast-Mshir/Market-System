import { useEffect, useSyncExternalStore } from "react";
import { useAuth } from "../app/auth";
import { entryQueue, lineQueue, subscribePending, type EntryQueue, type EntryValues, type LineQueue, type Snapshot } from "./pendingLines";

type Queue<V> = { snapshot: () => Snapshot<V>; hold: () => void; letGo: () => void };
function useQueue<V, Q extends Queue<V>>(queue: Q, work: boolean): Snapshot<V> & { queue: Q } {
  const now = useSyncExternalStore(subscribePending, () => queue.snapshot());
  useEffect(() => {
    if (!work) return;
    queue.hold();
    return () => queue.letGo();
  }, [queue, work]);
  return { ...now, queue };
}

/** This user's queue of one delivery, and what is in it now. With `work` no other tab may work on
 *  the delivery while this page is open. */
export function usePending(receiptId: string, work = false): Snapshot & { queue: LineQueue } {
  return useQueue(lineQueue(useAuth().me!.id, receiptId), work);
}

/** The same of a stock count. */
export function usePendingEntries(countId: string, work = false): Snapshot<EntryValues> & { queue: EntryQueue } {
  return useQueue(entryQueue(useAuth().me!.id, countId), work);
}
