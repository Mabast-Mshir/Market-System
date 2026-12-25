import { useEffect, useSyncExternalStore } from "react";
import { useAuth } from "../app/auth";
import { lineQueue, subscribePending, type LineQueue, type Snapshot } from "./pendingLines";

/** This user's queue of one delivery, and what is in it now. With `work` no other tab may work on
 *  the delivery while this page is open. */
export function usePending(receiptId: string, work = false): Snapshot & { queue: LineQueue } {
  const userId = useAuth().me!.id;
  const queue = lineQueue(userId, receiptId);
  const now = useSyncExternalStore(subscribePending, () => queue.snapshot());
  useEffect(() => {
    if (!work) return;
    queue.hold();
    return () => queue.letGo();
  }, [queue, work]);
  return { ...now, queue };
}
