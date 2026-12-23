import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch, withApproval, type ApprovalIn } from "../../api/client";
import type { components } from "../../api/schema";

export type BasketOut = components["schemas"]["BasketOut"];
export type BasketLine = BasketOut["lines"][number];

export const basketKey = ["basket", "current"] as const;
export const suspendedKey = ["basket", "suspended"] as const;

const BASE = "/api/baskets";
const SCAN_TIMEOUT_MS = 15_000;

/**
 * The till's open basket (null when there is none) and everything that changes it. Every
 * response replaces the cached basket: totals are the server's, nothing is summed here.
 * A suspended basket is no longer this till's, so a non-open response (suspend) empties it.
 */
export function useBasket() {
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: basketKey,
    queryFn: () => apiFetch<BasketOut | null>(`${BASE}/current`),
  });
  const replace = (out: BasketOut | null | undefined) =>
    queryClient.setQueryData<BasketOut | null>(basketKey, out && out.status === "open" ? out : null);
  const useReplacing = <V,>(fn: (v: V) => Promise<BasketOut | null | undefined>) =>
    // A refetch started before this change must not land after it and bring back the old basket.
    useMutation({ gcTime: 0, mutationFn: fn, onMutate: () => queryClient.cancelQueries({ queryKey: basketKey }), onSuccess: replace });

  const scan = useReplacing((code: string) =>
    apiFetch<BasketOut>(`${BASE}/current/scan`, {
      method: "POST",
      json: { code },
      ...(typeof AbortSignal.timeout === "function" ? { signal: AbortSignal.timeout(SCAN_TIMEOUT_MS) } : {}),
    }),
  );
  const attachCustomer = useReplacing((id: string) =>
    apiFetch<BasketOut>(`${BASE}/current/customer`, { method: "POST", json: { customer_id: id } }),
  );
  const detachCustomer = useReplacing((_: void) => apiFetch<BasketOut>(`${BASE}/current/customer`, { method: "DELETE" }));
  const addProduct = useReplacing((v: { productId: string; quantity: number }) =>
    apiFetch<BasketOut>(`${BASE}/current/lines`, { method: "POST", json: { product_id: v.productId, quantity: v.quantity } }),
  );
  const setQuantity = useReplacing((v: { lineId: string; quantity: number }) =>
    apiFetch<BasketOut>(`${BASE}/current/lines/${v.lineId}`, { method: "PATCH", json: { quantity: v.quantity } }),
  );
  // The server asks nobody to approve a line void; the reason is optional.
  const voidLine = useReplacing((v: { lineId: string; reason?: string }) =>
    apiFetch<BasketOut>(`${BASE}/current/lines/${v.lineId}/void`, { method: "POST", json: v.reason ? { reason: v.reason } : {} }),
  );
  const override = useReplacing((v: { lineId: string; unitPriceMinor: number; reason: string }) =>
    withApproval(
      (approval: ApprovalIn | undefined) =>
        apiFetch<BasketOut>(`${BASE}/current/lines/${v.lineId}/override`, {
          method: "POST",
          json: { unit_price_minor: v.unitPriceMinor, reason: v.reason, approval },
        }),
      "till.price_override",
    ),
  );
  const voidBasket = useReplacing((v: { reason: string }) =>
    withApproval(
      async (approval: ApprovalIn | undefined) => {
        await apiFetch<void>(`${BASE}/current/void`, { method: "POST", json: { reason: v.reason, approval } });
        return null; // 204: there is no basket any more
      },
      "till.void_basket",
    ),
  );
  // The card's code is a secret: callers reset this mutation once it has answered.
  const addCardLoad = useReplacing((v: { code: string; amountMinor: number }) =>
    apiFetch<BasketOut>(`${BASE}/current/card-loads`, { method: "POST", json: { code: v.code, amount_minor: v.amountMinor } }),
  );
  const voidCardLoad = useReplacing((loadId: string) =>
    apiFetch<BasketOut>(`${BASE}/current/card-loads/${loadId}/void`, { method: "POST" }),
  );
  const suspend = useReplacing((_: void) => apiFetch<BasketOut>(`${BASE}/current/suspend`, { method: "POST" }));
  const resume = useReplacing((id: string) => apiFetch<BasketOut>(`${BASE}/${id}/resume`, { method: "POST" }));

  return {
    basket: query.data ?? null,
    isPending: query.isPending,
    error: query.error,
    refetch: () => queryClient.invalidateQueries({ queryKey: basketKey }),
    scan, attachCustomer, detachCustomer, addCardLoad, voidCardLoad, addProduct, setQuantity, voidLine, override, voidBasket, suspend, resume,
  };
}

export function useSuspended(enabled = true) {
  return useQuery({
    queryKey: suspendedKey,
    enabled,
    staleTime: 0,
    queryFn: () => apiFetch<BasketOut[]>(`${BASE}/suspended`),
  });
}
