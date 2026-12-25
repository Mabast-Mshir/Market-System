import { useSyncExternalStore } from "react";
import { useAuth } from "../app/auth";
import { lineQueue, subscribePending, type LineQueue, type Snapshot } from "./pendingLines";

/** This user's queue of one delivery, and what is in it now. */
export function usePending(receiptId: string): Snapshot & { queue: LineQueue } {
  const userId = useAuth().me!.id;
  const queue = lineQueue(userId, receiptId);
  const now = useSyncExternalStore(subscribePending, () => queue.snapshot());
  return { ...now, queue };
}
