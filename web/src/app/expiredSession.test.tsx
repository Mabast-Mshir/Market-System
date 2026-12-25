import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/queryClient";
import { initI18n } from "../i18n";
import { STORE } from "../features/products/testUtils";
import { order } from "../features/purchasing/testData";
import { receipt, receiptLine } from "../features/goods-in/testData";
import { supplier, supply } from "../features/suppliers/testData";
import { fakeTabs } from "../test/fakeTabs";
import { App } from "./App";
import { AuthProvider } from "./AuthProvider";

const PERMISSIONS = ["purchase_orders.manage", "costs.view", "catalogue.view"];
const person = (id: string) => ({ id, username: id, display_name: id, role: "manager", permissions, store: STORE });
let permissions = PERMISSIONS;
let who: string | null;
let stored = order();
const requests: { method: string; path: string; body: unknown }[] = [];

beforeEach(async () => {
  await initI18n("en");
  who = "mona";
  permissions = PERMISSIONS;
  stored = order();
  requests.length = 0;
  vi.stubGlobal("fetch", async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status });
    requests.push({ method, path, body: init.body ? JSON.parse(String(init.body)) : null });
    if (path === "/api/auth/login") {
      who = JSON.parse(String(init.body)).username;
      return reply(200, person(who!));
    }
    if (path === "/api/auth/logout") return reply(200, null);
    if (who === null) return reply(401, { error: { code: "not_authenticated", message: "x", details: null } });
    if (path === "/api/auth/me") return reply(200, person(who));
    if (path === "/api/purchase-orders/o1" && method === "PUT") {
      return reply(200, (stored = { ...stored, updated_at: "2026-12-20T09:30:00Z", lines: [{ ...stored.lines[0], packs: 5, quantity: 60 }, stored.lines[1]] }));
    }
    if (path === "/api/purchase-orders/o1") return reply(200, stored);
    if (path.startsWith("/api/suppliers?")) return reply(200, { items: [supplier()], next_cursor: null });
    return reply(200, { items: [], next_cursor: null });
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function openAt(path: string) {
  window.history.pushState({}, "", path);
  const client = createQueryClient();
  render(<QueryClientProvider client={client}><AuthProvider><App /></AuthProvider></QueryClientProvider>);
}
async function typePacks(text: string) {
  const field = await screen.findByLabelText("Packs: Milk");
  await userEvent.clear(field);
  await userEvent.type(field, text);
}
async function signIn(name: string) {
  await userEvent.type(await screen.findByLabelText("Username"), name);
  await userEvent.type(screen.getByLabelText("Password"), "pw{Enter}");
}
async function expire() {
  who = null;
  await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
}
const restore = () => screen.findByRole("button", { name: "Restore what I typed" });

describe("a session that expires while an order is edited", () => {
  it("offers what was typed to the same user after signing in again, and saves it", async () => {
    await openAt("/orders/o1");
    await typePacks("5");
    await expire();
    await signIn("mona");
    expect(await screen.findByLabelText("Packs: Milk")).toHaveValue("3");
    await userEvent.click(await restore());
    expect(await screen.findByLabelText("Packs: Milk")).toHaveValue("5");
    expect(screen.queryByRole("button", { name: "Restore what I typed" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(localStorage.length + sessionStorage.length).toBe(0);
  });

  it("does so for a new order", async () => {
    await openAt("/orders/new");
    await userEvent.selectOptions(await screen.findByLabelText("Supplier"), await screen.findByRole("option", { name: "Acme Foods" }));
    await userEvent.type(screen.getByLabelText("Notes"), "weekly");
    await expire();
    await signIn("mona");
    await userEvent.click(await restore());
    expect(await screen.findByLabelText("Notes")).toHaveValue("weekly");
  });

  it("restores over an order that was sent meanwhile, and does not lose it silently", async () => {
    await openAt("/orders/o1");
    await typePacks("5");
    await expire();
    stored = { ...stored, status: "sent", updated_at: "2026-12-20T09:00:00Z" };
    await signIn("mona");
    await userEvent.click(await restore());
    expect(await screen.findByLabelText("Packs: Milk")).toHaveValue("5");
  });

  it("forgets it when told to, for another user, and on signing out", async () => {
    await openAt("/orders/o1");
    await typePacks("5");
    await expire();
    await signIn("mona");
    await userEvent.click(await screen.findByRole("button", { name: "Forget it" }));
    expect(screen.queryByRole("button", { name: "Restore what I typed" })).toBeNull();

    await typePacks("6");
    await expire();
    await signIn("omar");
    expect(await screen.findByLabelText("Packs: Milk")).toHaveValue("3");
    expect(screen.queryByRole("button", { name: "Restore what I typed" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await signIn("mona");
    expect(await screen.findByLabelText("Packs: Milk")).toHaveValue("3");
    expect(screen.queryByRole("button", { name: "Restore what I typed" })).toBeNull();
  });

  it("keeps nothing that the user left behind on purpose", async () => {
    await openAt("/orders/o1");
    await typePacks("5");
    await userEvent.click(screen.getByRole("link", { name: "Back to purchase orders" }));
    await userEvent.click(await screen.findByRole("button", { name: "Leave without saving" }));
    await screen.findByRole("heading", { name: "Purchase orders" });
    who = null;
    await userEvent.selectOptions(screen.getByLabelText("Status"), "Sent"); // a request that finds the session gone
    await signIn("mona");
    await act(async () => window.history.pushState({}, "", "/orders/o1"));
    act(() => { window.dispatchEvent(new PopStateEvent("popstate")); });
    await waitFor(async () => expect(await screen.findByLabelText("Packs: Milk")).toHaveValue("3"));
    expect(screen.queryByRole("button", { name: "Restore what I typed" })).toBeNull();
  });

  it("sends the lines of a delivery that were pending once the same user is back, and never as another", async () => {
    const scan = { product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", track_expiry: false, quantity: 24, source: "case" };
    const before = globalThis.fetch;
    let lost = true;
    let lines: ReturnType<typeof receiptLine>[] = [];
    vi.stubGlobal("fetch", async (path: string, init: RequestInit = {}) => {
      if (who === null || path.startsWith("/api/auth")) return before(path, init);
      const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
      if (path === "/api/goods-in/r1") return reply(receipt({ order_id: null, order_number: null, lines }));
      if (path === "/api/stock/scan") return reply(scan);
      if (path.endsWith("/supply")) return reply(supply({ suppliers: [] }));
      if (!path.includes("/lines/")) return before(path, init);
      requests.push({ method: "PUT", path, body: `as ${who}` });
      if (lost) throw new TypeError("offline");
      const line = receiptLine({ id: path.split("/").at(-1), quantity: 24 });
      lines = [...lines, line];
      return reply(line);
    });
    permissions = ["goods_in.receive"];
    await openAt("/goods-in/r1");
    await userEvent.type(await screen.findByLabelText("Scan a barcode"), "case{Enter}");
    await userEvent.click(await screen.findByRole("button", { name: "Save line" }));
    expect(await screen.findByText("1 line not saved yet")).toBeInTheDocument();
    who = null;
    await userEvent.click(screen.getByRole("button", { name: "Try now" }));
    await screen.findByLabelText("Username");
    lost = false;
    await signIn("mona");
    expect(await screen.findByRole("row", { name: /Milk.*24 pieces/ })).toBeInTheDocument();
    await waitFor(() => expect(sessionStorage.length).toBe(0));
    const sent = requests.filter((r) => r.path.includes("/lines/"));
    expect(new Set(sent.map((r) => r.path)).size).toBe(1);

    // signing out asks while a line is pending; the next user neither sees nor sends it
    lost = true;
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "case{Enter}");
    await userEvent.click(await screen.findByRole("button", { name: "New line" }));
    await userEvent.click(await screen.findByRole("button", { name: "Save line" }));
    await screen.findByText("1 line not saved yet");
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByText(/someone else signs in on this device/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Leave all the same" }));
    lost = false;
    await signIn("omar");
    await screen.findByRole("heading", { name: /Delivery from/ });
    expect(sessionStorage.length).toBe(0);
    expect(requests.filter((r) => r.body === "as omar")).toEqual([]);
  });

  it.each([true, false])("gives back a half-typed line of a delivery (Web Locks: %s)", async (locks) => {
    const uninstall = locks ? fakeTabs().install() : () => {};
    try {
      const before = globalThis.fetch;
      vi.stubGlobal("fetch", async (path: string, init: RequestInit = {}) => {
        if (who === null || path.startsWith("/api/auth")) return before(path, init);
        const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
        if (path === "/api/goods-in/r1") return reply(receipt({ order_id: null, order_number: null }));
        if (path === "/api/stock/scan") return reply({ product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", track_expiry: false, quantity: 24, source: "case" });
        if (path.endsWith("/supply")) return reply(supply({ suppliers: [] }));
        return before(path, init);
      });
      permissions = ["goods_in.receive"];
      await openAt("/goods-in/r1");
      await userEvent.type(await screen.findByLabelText("Scan a barcode"), "case{Enter}");
      const packs = await screen.findByLabelText("How many packs");
      await userEvent.clear(packs);
      await userEvent.type(packs, "7");
      who = null;
      await act(() => new Promise((r) => setTimeout(r, 300)));
      await userEvent.keyboard("16001018{Enter}"); // this look-up finds the session gone
      await signIn("mona");
      expect(await screen.findByLabelText("How many packs")).toHaveValue("7");
      expect(screen.getByText(/You had not saved this line/)).toBeInTheDocument();
      expect(screen.getByText(/1 scan was lost/)).toBeInTheDocument();
    } finally {
      cleanup();
      uninstall();
    }
  });
});
