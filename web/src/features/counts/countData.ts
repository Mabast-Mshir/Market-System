import { useInfiniteQuery, useQuery, type InfiniteData, type QueryClient } from "@tanstack/react-query";
import { useRef } from "react";
import { apiFetch } from "../../api/client";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { pollHeaders, useTimedReads, type Timed } from "../../lib/useTimedReads";
import { ALWAYS, read } from "../goods-in/receiptData";
import type { Count, Entry, EntryPage, ToCount } from "./types";

export const URL = "/api/stock-counts";
const ALL = ["counts"] as const;
export const countKey = (id: string) => [...ALL, "detail", id] as const;
const entriesKey = (id: string) => [...ALL, "entries", id] as const;
const ofProductKey = (id: string, productId: string) => [...ALL, "of", id, productId] as const;
const toCountKey = (id: string) => [...ALL, "to-count", id] as const;
const reviewKey = (id: string) => [...ALL, "review", id] as const;
/** What the review shows is read for one version of the count: another one is another review. */
export const reviewPartKey = (id: string, version: number, part: string) => [...reviewKey(id), version, part] as const;

/** Whoever counts must not wait long to hear what is already counted. */
const ASK_MS = 6_000;

/** Every page of a list. */
export async function readAll<T>(path: string, ms?: number, enough: (last: T) => boolean = () => false, timed?: Timed): Promise<T[]> {
  const found: T[] = [];
  let cursor: string | null = null;
  do {
    const at: string = `${path}${path.includes("?") ? "&" : "?"}limit=200${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""}`;
    const page: { items: T[]; next_cursor: string | null } = ms === undefined ? await read(at, timed) : await apiFetch(at, { signal: timeoutSignal(ms), headers: timed && pollHeaders(timed) });
    found.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor && !enough(found[found.length - 1]));
  return found;
}

const EVERY: Partial<Record<string, number>> = { open: 20_000, review: 20_000, posting: 2_000 };
/** Others count too, and somebody ends it: the page follows. */
export function useCount(id: string) {
  const timed = useRef(false);
  const query = useQuery({
    queryKey: countKey(id),
    queryFn: () => read<Count>(`${URL}/${id}`, timed),
    staleTime: 0,
    ...ALWAYS,
  });
  useTimedReads(timed, query.refetch, EVERY[query.data?.status ?? ""] ?? false);
  return query;
}

/** Everyone's entries, the latest first. */
export function useEntries(id: string, live: boolean) {
  const timed = useRef(false);
  const query = useInfiniteQuery({
    queryKey: entriesKey(id),
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => read<EntryPage>(`${URL}/${id}/entries${pageParam ? `?cursor=${encodeURIComponent(pageParam)}` : ""}`, timed),
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 0,
    ...ALWAYS,
  });
  useTimedReads(timed, query.refetch, live ? 30_000 : false);
  return query;
}

const ofProduct = (id: string, productId: string) => ({
  queryKey: ofProductKey(id, productId),
  queryFn: () => readAll<Entry>(`${URL}/${id}/entries?product_id=${productId}`, ASK_MS),
  staleTime: 0,
  retry: false,
  ...ALWAYS,
});
/** What the count has of one product so far, whoever counted it. */
export const useOfProduct = (id: string, productId: string | undefined) =>
  useQuery({ ...ofProduct(id, productId ?? ""), enabled: productId !== undefined });
/** The same, asked now. */
export const askOfProduct = (client: QueryClient, id: string, productId: string) => client.fetchQuery(ofProduct(id, productId));

/** The products the count waits for: those below zero, and those to be counted again. */
export function useToCount(id: string) {
  const timed = useRef(false);
  const query = useQuery({
    queryKey: toCountKey(id),
    queryFn: () => readAll<ToCount>(`${URL}/${id}/products`, undefined, undefined, timed),
    staleTime: 0,
    ...ALWAYS,
  });
  useTimedReads(timed, query.refetch, 30_000);
  return query;
}

type Pages = InfiniteData<EntryPage>;
/** The best that this browser knows of a product: asked, or from the list on the page. */
export function knownEntries(client: QueryClient, id: string, productId: string): Entry[] {
  const asked = client.getQueryData<Entry[]>(ofProductKey(id, productId));
  return asked ?? client.getQueryData<Pages>(entriesKey(id))?.pages.flatMap((p) => p.items).filter((e) => e.product_id === productId) ?? [];
}

/**
 * Puts an entry that the server confirmed among those read, and takes away what it replaced. A
 * read that is under way may be older, so it is given up and made again.
 */
export async function takeConfirmedEntry(client: QueryClient, countId: string, entryId: string, entry: Entry | null, replaces: readonly string[]): Promise<void> {
  const keep = (e: Entry) => e.id !== entryId && !replaces.includes(e.id);
  const added = entry && !entry.replaced_at ? [entry] : [];
  void client.cancelQueries({ queryKey: entriesKey(countId) });
  client.setQueryData<Pages>(entriesKey(countId), (data) =>
    data && { ...data, pages: data.pages.map((p, i) => ({ ...p, items: [...(i === 0 ? added : []), ...p.items.filter(keep)] })) });
  if (entry) {
    const key = ofProductKey(countId, entry.product_id);
    void client.cancelQueries({ queryKey: key });
    client.setQueryData<Entry[]>(key, (items) => items && [...added, ...items.filter(keep)]);
  }
  await refreshEntries(client, countId);
}

export async function refreshEntries(client: QueryClient, countId: string): Promise<void> {
  await Promise.all([entriesKey(countId), [...ALL, "of", countId], toCountKey(countId)].map((queryKey) => client.invalidateQueries({ queryKey })));
}

/** Everything about the count is read again: someone changed it. */
export async function refreshCount(client: QueryClient, countId: string): Promise<void> {
  await Promise.all([countKey(countId), reviewKey(countId), [...ALL, "list"], entriesKey(countId), toCountKey(countId)].map((queryKey) => client.invalidateQueries({ queryKey })));
}

export const LIST = [...ALL, "list"] as const;
