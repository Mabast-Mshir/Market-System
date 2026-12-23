import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../../api/queryClient";
import { useBasket, type BasketOut } from "./useBasket";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const basket = (id: string): BasketOut =>
  ({ id, status: "open", lines: [], totals: { amount_minor: 0, tax_minor: 0, total_minor: 0, goods_total_minor: 0, bands: [] }, promotions: [], discount_minor: 0, customer: null, card_loads: [], suspended_at: null, expires_at: null }) as BasketOut;

beforeEach(() => {
  mocked.mockReset();
});

describe("useBasket", () => {
  it("a refetch started before a mutation cannot overwrite the newer basket", async () => {
    const client = createQueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
    let releaseStale!: (b: BasketOut) => void;
    mocked.mockImplementation(async (path: string, init?: { method?: string }) => {
      if (init?.method === "POST") return basket("new");
      if (path === "/api/baskets/current") {
        if (mocked.mock.calls.filter((c) => c[0] === path).length === 1) return null; // first load
        return new Promise<BasketOut>((r) => (releaseStale = r)); // the slow refetch
      }
      throw new Error(`unexpected ${init?.method} ${path}`);
    });
    const { result } = renderHook(() => useBasket(), { wrapper });
    await waitFor(() => expect(result.current.isPending).toBe(false));
    act(() => void result.current.refetch());
    await waitFor(() => expect(releaseStale).toBeDefined());
    await act(async () => { await result.current.scan.mutateAsync("123"); });
    await waitFor(() => expect(result.current.basket?.id).toBe("new"));
    await act(async () => {
      releaseStale(basket("stale"));
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(result.current.basket?.id).toBe("new");
  });
});
