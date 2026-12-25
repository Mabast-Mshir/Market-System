import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { apiFetch } from "../../api/client";
import type { LineQueue, Snapshot } from "../../lib/pendingLines";
import { timeoutSignal } from "../../lib/timeoutSignal";
import type { Supply } from "../suppliers/types";
import type { Order } from "../purchasing/types";
import type { Receipt, ReceiptLine } from "./types";

export const receiptKey = (id: string) => ["goods-in", "detail", id] as const;
/** Without a connection a request fails at once, and the page can say so. */
export const ALWAYS = { networkMode: "always" } as const;
/** A connection may hang instead of failing: nothing on these pages waits for ever. */
export const READ_MS = 20_000;
/** Finishing 300 lines takes the server some seconds. No answer by then: it may be done or not. */
export const WRITE_MS = 60_000;
export const read = <T,>(path: string) => apiFetch<T>(path, { signal: timeoutSignal(READ_MS) });

export const useReceipt = (id: string) =>
  useQuery({
    queryKey: receiptKey(id),
    queryFn: () => read<Receipt>(`/api/goods-in/${id}`),
    refetchInterval: (query) => (query.state.data?.status === "draft" ? 30_000 : false), // what colleagues add
    staleTime: 0,
    ...ALWAYS,
  });

/** A line that a colleague removed, or that was left out, takes its unchecked codes with it. */
export function useChecksOfLines(id: string, read: { data?: Receipt; isFetchedAfterMount: boolean }, { queue, lines }: Snapshot & { queue: LineQueue }): void {
  const client = useQueryClient();
  const { data, isFetchedAfterMount: fresh } = read;
  useEffect(() => {
    // Not `data`: a line that was confirmed a moment ago is in the cache before it is there.
    const now = client.getQueryData<Receipt>(receiptKey(id));
    if (fresh && now?.status === "draft") queue.keepChecksOf(now.lines.map((l) => l.id));
  }, [client, id, queue, lines, data, fresh]);
}

export const useOrder = (id: string | null | undefined) =>
  useQuery({
    queryKey: ["orders", "detail", id],
    queryFn: () => read<Order>(`/api/purchase-orders/${id}`),
    enabled: Boolean(id),
    ...ALWAYS,
  });

export const supplyKey = (productId: string) => ["goods-in", "supply", productId] as const;
/** Whether a product tracks expiry, and how its suppliers pack it. */
export const useSupply = (productId: string) =>
  useQuery({
    queryKey: supplyKey(productId),
    queryFn: () => read<Supply>(`/api/products/${productId}/supply`),
    ...ALWAYS,
  });

/**
 * Puts a line the server confirmed into the delivery as read. A read that is under way may have
 * begun before the line was stored, so it is given up and made again.
 */
export async function takeConfirmed(client: QueryClient, receiptId: string, lineId: string, line: ReceiptLine | null): Promise<void> {
  const key = receiptKey(receiptId);
  void client.cancelQueries({ queryKey: key });
  client.setQueryData<Receipt>(key, (receipt) => {
    if (!receipt) return undefined;
    const at = receipt.lines.findIndex((l) => l.id === lineId);
    const lines = receipt.lines.filter((l) => l.id !== lineId);
    if (line) lines.splice(at === -1 ? lines.length : at, 0, line);
    return { ...receipt, lines, line_count: lines.length };
  });
  await client.invalidateQueries({ queryKey: ["goods-in"], predicate: (q) => q.queryKey[1] !== "supply" });
}
