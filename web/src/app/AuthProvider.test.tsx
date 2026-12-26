import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import i18next from "i18next";
import { initI18n } from "../i18n";
import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../api/client";
import { createQueryClient } from "../api/queryClient";
import { AuthProvider } from "./AuthProvider";
import { useAuth } from "./auth";
import { clearManualSales, manualSaleState, sendManualSale } from "../features/manual-sales/manualSaleKey";

const meBody = {
  id: "u1", username: "admin", display_name: "Admin", role: "owner", permissions: ["users.manage"],
  store: {
    id: "s1", code: "MAIN", name: "Main", currency_code: "IQD", currency_exponent: 0,
    default_locale: "ar", prices_include_tax: true, timezone: "Asia/Baghdad",
  },
};

function json(status: number, body: unknown) {
  return new Response(body === undefined ? null : JSON.stringify(body), { status });
}

function Probe() {
  const { me, loading, can, login, logout } = useAuth();
  if (loading) return <p>loading</p>;
  return (
    <div>
      <p>{me ? `hello ${me.display_name}` : "anonymous"}</p>
      <p>{can("users.manage") ? "can-manage" : "cannot-manage"}</p>
      <button onClick={() => login("admin", "pw").catch(() => {})}>login</button>
      <button onClick={() => logout()}>logout</button>
    </div>
  );
}

function Reach() {
  const { unreachable } = useAuth();
  return unreachable ? <p>unreachable<button onClick={unreachable.retry}>again</button></p> : <Probe />;
}

function setup(children: ReactNode = <Probe />) {
  const qc = createQueryClient();
  render(
    <QueryClientProvider client={qc}>
      <AuthProvider>{children}</AuthProvider>
    </QueryClientProvider>,
  );
  return qc;
}

beforeAll(() => initI18n("en"));
afterEach(() => {
  vi.unstubAllGlobals();
  applyReset();
});
function applyReset() {
  document.documentElement.removeAttribute("dir");
}

describe("AuthProvider", () => {
  it("treats a 401 from /me as signed out", async () => {
    vi.stubGlobal("fetch", vi.fn(async () =>
      json(401, { error: { code: "not_authenticated", message: "no", details: null } })));
    setup();
    expect(await screen.findByText("anonymous")).toBeInTheDocument();
    expect(screen.getByText("cannot-manage")).toBeInTheDocument();
  });

  it("no answer is not signed out: it says so, tries again by itself, and goes on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let answer: () => Promise<Response> = async () => {
      throw new TypeError("offline");
    };
    const calls = vi.fn(() => answer());
    vi.stubGlobal("fetch", calls);
    setup(<Reach />);
    expect(await screen.findByText("unreachable")).toBeInTheDocument();
    answer = async () => json(502, "bad gateway");
    await vi.advanceTimersByTimeAsync(2100);
    await waitFor(() => expect(calls).toHaveBeenCalledTimes(2));
    expect(screen.getByText("unreachable")).toBeInTheDocument();
    answer = async () => json(200, { ...meBody, store: { ...meBody.store, default_locale: "en" } });
    window.dispatchEvent(new Event("online"));
    expect(await screen.findByText("hello Admin")).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("gives up on a request that hangs", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const timeout = AbortSignal.timeout;
    Object.assign(AbortSignal, { timeout: undefined }); // node's own does not follow the fake timers
    vi.stubGlobal("fetch", vi.fn((_: string, init: RequestInit) => new Promise((_ok, fail) => init.signal?.addEventListener("abort", () => fail(new DOMException("x", "AbortError"))))));
    setup(<Reach />);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(await screen.findByText("unreachable")).toBeInTheDocument();
    Object.assign(AbortSignal, { timeout });
    vi.useRealTimers();
  });

  it("a 401 after that leads to the sign-in page, and the button tries at once", async () => {
    let signedOut = false;
    vi.stubGlobal("fetch", vi.fn(async () => {
      if (signedOut) return json(401, { error: { code: "not_authenticated", message: "no", details: null } });
      throw new TypeError("offline");
    }));
    setup(<Reach />);
    await screen.findByText("unreachable");
    signedOut = true;
    await userEvent.click(screen.getByRole("button", { name: "again" }));
    expect(await screen.findByText("anonymous")).toBeInTheDocument();
  });

  it("sets lang/dir from the resolved language: ckb store has no translation, so ltr/en", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(200, { ...meBody, store: { ...meBody.store, default_locale: "ckb" } })));
    setup();
    expect(await screen.findByText("hello Admin")).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("ltr");
    expect(document.documentElement.lang).toBe("en");
  });

  it("applies the store locale and direction after login", async () => {
    const fetchMock = vi.fn(async (url: string) =>
      url.endsWith("/me")
        ? json(401, { error: { code: "not_authenticated", message: "no", details: null } })
        : json(200, meBody));
    vi.stubGlobal("fetch", fetchMock);
    setup();
    await userEvent.click(await screen.findByText("login"));
    expect(await screen.findByText("hello Admin")).toBeInTheDocument();
    expect(screen.getByText("can-manage")).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("rtl");
    expect(i18next.language).toBe("ar");
  });

  it("a failed logout call still signs out locally and does not reject", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) =>
      url.endsWith("/logout") ? Promise.reject(new TypeError("offline")) : json(200, meBody)));
    setup();
    await userEvent.click(await screen.findByText("logout"));
    expect(await screen.findByText("anonymous")).toBeInTheDocument();
  });

  it("a 401 from a query after login returns to the login state and clears the cache", async () => {
    const expired = { error: { code: "not_authenticated", message: "no", details: null } };
    vi.stubGlobal("fetch", vi.fn(async (url: string) =>
      url.endsWith("/me") ? json(200, meBody) : json(401, expired)));
    function Data() {
      useQuery({ queryKey: ["products"], queryFn: () => apiFetch("/api/catalogue/products") });
      return null;
    }
    const qc = setup(<><Probe /><Data /></>);
    qc.setQueryData(["other"], 1);
    expect(await screen.findByText("anonymous")).toBeInTheDocument();
    expect(qc.getQueryData(["other"])).toBeUndefined();
  });

  it("a 401 from the login request itself is not a session expiry", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) =>
      json(401, { error: { code: url.endsWith("/me") ? "not_authenticated" : "invalid_credentials", message: "x", details: null } })));
    setup();
    await userEvent.click(await screen.findByText("login"));
    await waitFor(() => expect(screen.getByText("anonymous")).toBeInTheDocument());
  });

  it("logout clears the query cache and signs out", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) =>
      init?.method === "POST" && url.endsWith("/logout") ? json(204, undefined) : json(200, meBody));
    vi.stubGlobal("fetch", fetchMock);
    const qc = setup();
    expect(await screen.findByText("hello Admin")).toBeInTheDocument();
    qc.setQueryData(["products"], [1, 2, 3]);
    await userEvent.click(screen.getByText("logout"));
    await waitFor(() => expect(screen.getByText("anonymous")).toBeInTheDocument());
    expect(qc.getQueryData(["products"])).toBeUndefined();
  });

  it("logout keeps a parked manual sale (outcome unknown) and its key (M13)", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/auth/me")) return json(200, meBody);
      if (url.endsWith("/api/sales/manual")) return json(504, undefined);
      return json(204, undefined);
    });
    setup();
    await screen.findByText("hello Admin");
    const sale = { occurred_at: "2026-12-20T09:30:00Z", lines: [], tenders: [], note: "slip" };
    await sendManualSale("s1", sale);
    const { parked } = manualSaleState("s1");
    expect(parked?.sale).toEqual(sale);
    await userEvent.click(screen.getByRole("button", { name: "logout" }));
    await screen.findByText("anonymous");
    // dropping it would let the same slip, typed again, be recorded twice
    expect(manualSaleState("s1").parked).toEqual(parked);
    clearManualSales();
  });
});
