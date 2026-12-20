import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";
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
