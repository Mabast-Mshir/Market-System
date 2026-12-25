import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/queryClient";
import { initI18n } from "../i18n";
import { STORE } from "../features/products/testUtils";
import { order } from "../features/purchasing/testData";
import { supplier } from "../features/suppliers/testData";
import { App } from "./App";
import { AuthProvider } from "./AuthProvider";

const PERMISSIONS = ["purchase_orders.manage", "costs.view", "catalogue.view"];
const person = (id: string) => ({ id, username: id, display_name: id, role: "manager", permissions: PERMISSIONS, store: STORE });
let who: string | null;
let stored = order();
const requests: { method: string; path: string; body: unknown }[] = [];

beforeEach(async () => {
  await initI18n("en");
  who = "mona";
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
});
