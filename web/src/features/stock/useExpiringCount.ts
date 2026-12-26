import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../api/client";
import type { components } from "../../api/schema";
import { useAuth } from "../../app/auth";
import { timeoutSignal } from "../../lib/timeoutSignal";
import { BACKGROUND_POLL_HEADERS } from "../ops/OpsBanner";

export const COUNT_POLL_MS = 5 * 60 * 1000;

/** How many batches need a look today, and the shop's setting of how early it wants to know. */
export function useExpiringCount() {
  const { can } = useAuth();
  return useQuery({
    queryKey: ["stock", "expiring-count"],
    // A background poll: it must not keep a forgotten session alive.
    queryFn: () => apiFetch<components["schemas"]["ExpiringCount"]>("/api/stock/expiring/count", { headers: BACKGROUND_POLL_HEADERS, signal: timeoutSignal(20_000) }),
    enabled: can("stock.view"),
    refetchInterval: COUNT_POLL_MS,
    retry: false,
  });
}
