import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/queryClient";
import { initI18n } from "../i18n";
import { App } from "./App";
import { AuthContext, type AuthValue } from "./auth";

beforeAll(() => initI18n("en"));

describe("App route guard", () => {
  it("sends a manager without users.manage from /users to the first permitted route", () => {
    window.history.pushState({}, "", "/users");
    const perms = ["catalogue.view", "stock.view"];
    const value: AuthValue = {
      me: {
        id: "u", username: "m", display_name: "Mgr", role: "manager", permissions: perms,
        store: { id: "s", code: "M", name: "Main", currency_code: "USD", currency_exponent: 2,
          default_locale: "en", prices_include_tax: true, timezone: "UTC" },
      },
      loading: false,
      can: (p) => perms.includes(p),
      login: async () => {},
      logout: async () => {},
    };
    render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthContext.Provider value={value}><App /></AuthContext.Provider>
      </QueryClientProvider>,
    );
    expect(window.location.pathname).toBe("/products");
    expect(screen.queryByRole("link", { name: "Users" })).toBeNull();
  });
});

it("says that the server cannot be reached, and never asks to sign in for that", async () => {
  window.history.pushState({}, "", "/goods-in/r1");
  const retry = vi.fn();
  const value: AuthValue = { me: null, loading: false, unreachable: { retry }, can: () => false, login: async () => {}, logout: async () => {} };
  render(
    <QueryClientProvider client={createQueryClient()}>
      <AuthContext.Provider value={value}><App /></AuthContext.Provider>
    </QueryClientProvider>,
  );
  expect(screen.getByRole("heading", { name: "Cannot reach the shop's server" })).toBeInTheDocument();
  expect(screen.queryByLabelText("Password")).toBeNull();
  screen.getByRole("button", { name: "Try again" }).click();
  expect(retry).toHaveBeenCalled();
  expect(window.location.pathname).toBe("/goods-in/r1");
});

describe("App /till route", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("renders the till app outside the back-office Shell and sign-in", async () => {
    window.history.pushState({}, "", "/till");
    vi.stubGlobal("fetch", async () =>
      new Response(JSON.stringify({ error: { code: "not_a_till", message: "Not a till", details: null } }), { status: 404 }),
    );
    render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthContext.Provider value={{ me: null, loading: false, can: () => false, login: async () => {}, logout: async () => {} }}>
          <App />
        </AuthContext.Provider>
      </QueryClientProvider>,
    );
    expect(await screen.findByText("This computer is not registered as a till")).toBeInTheDocument();
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.queryByLabelText("Password")).toBeNull();
  });
});
