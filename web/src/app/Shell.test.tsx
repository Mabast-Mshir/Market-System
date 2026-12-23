import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { initI18n } from "../i18n";
import { AuthContext, type AuthValue, type Me } from "./auth";
import { Shell } from "./Shell";

const store = {
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: "en", prices_include_tax: true, timezone: "UTC",
};

function me(permissions: string[]): Me {
  return { id: "u1", username: "mgr", display_name: "Mona Manager", role: "manager", permissions, store };
}

function renderShell(permissions: string[], overrides: Partial<AuthValue> = {}) {
  const value: AuthValue = {
    me: me(permissions),
    loading: false,
    can: (p) => permissions.includes(p),
    login: vi.fn(),
    logout: vi.fn(async () => {}),
    ...overrides,
  };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AuthContext.Provider value={value}>
        <MemoryRouter initialEntries={["/products"]}>
          <Shell />
        </MemoryRouter>
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  return value;
}

beforeAll(() => initI18n("en"));

describe("Shell", () => {
  it("shows only the nav items the user may use", () => {
    renderShell(["catalogue.view", "catalogue.import", "stock.view"]);
    const nav = screen.getByRole("navigation");
    expect(within(nav).getByRole("link", { name: "Products" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Import" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Stock" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Users" })).toBeNull();
    expect(within(nav).queryByRole("link", { name: "Roles" })).toBeNull();
  });

  it("shows Users and Roles to those who manage them", () => {
    renderShell(["users.manage", "roles.manage"]);
    const nav = screen.getByRole("navigation");
    expect(within(nav).getByRole("link", { name: "Users" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Roles" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Products" })).toBeNull();
  });

  it("nav hides tills for non-admin", () => {
    renderShell(["catalogue.view", "stock.view"]);
    const nav = screen.getByRole("navigation");
    expect(within(nav).queryByRole("link", { name: "Tills" })).toBeNull();
    expect(within(nav).queryByRole("link", { name: "Checkout settings" })).toBeNull();
  });

  it("shows Tills and Checkout settings to those who manage them", () => {
    renderShell(["tills.manage", "settings.manage"]);
    const nav = screen.getByRole("navigation");
    expect(within(nav).getByRole("link", { name: "Tills" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Checkout settings" })).toBeInTheDocument();
  });

  it("mounts the ops banner only for settings.manage (no request otherwise)", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ jobs: [] }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      renderShell(["catalogue.view"]);
      await new Promise((r) => setTimeout(r, 20));
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows the store, the user and a working sign-out button", async () => {
    const auth = renderShell(["catalogue.view"]);
    expect(screen.getByText("Main Store")).toBeInTheDocument();
    expect(screen.getByText("Mona Manager")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(auth.logout).toHaveBeenCalled();
  });

  it("nav items gated by permission", () => {
    renderShell(["reports.view"]);
    const nav = screen.getByRole("navigation");
    expect(within(nav).getByRole("link", { name: "Z report" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Manual sales" })).toBeNull();
  });

  it("shows manual sales only with sales.manual_entry", () => {
    renderShell(["sales.manual_entry"]);
    const nav = screen.getByRole("navigation");
    expect(within(nav).getByRole("link", { name: "Manual sales" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Z report" })).toBeNull();
  });
});

describe("Shell pricing navigation", () => {
  const links = () => ["Promotions", "Price lists", "Upcoming prices", "Shelf labels", "Reduced stickers"].filter((n) => screen.queryByRole("link", { name: n }));

  it.each([
    [["promotions.manage"], ["Promotions"]],
    [["prices.edit"], ["Price lists"]],
    [["catalogue.view"], ["Upcoming prices", "Shelf labels"]],
    [["markdowns.create"], ["Reduced stickers"]],
    [["stock.view"], []],
  ])("%j shows %j", async (permissions, expected) => {
    await initI18n("en");
    renderShell(permissions);
    expect(links()).toEqual(expected);
  });
});
