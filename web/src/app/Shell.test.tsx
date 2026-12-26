import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { initI18n } from "../i18n";
import { AuthContext, type AuthValue, type Me } from "./auth";
import { currentEntry, MENU } from "./menu";
import { Shell } from "./Shell";

const store = {
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: "en", prices_include_tax: true, timezone: "UTC",
};

function me(permissions: string[]): Me {
  return { id: "u1", username: "mgr", display_name: "Mona Manager", role: "manager", permissions, store };
}

function renderShell(permissions: string[], overrides: Partial<AuthValue> = {}, at = "/products") {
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
        <MemoryRouter initialEntries={[at]}>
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

  it("says beside Expiry dates how many need a look, asking as a background poll", async () => {
    let count = 7;
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) => new Response(JSON.stringify({ count, days: 3 }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      renderShell(["stock.view"]);
      expect(await screen.findByRole("link", { name: "Expiry dates 7 batches need a look" })).toBeInTheDocument();
      expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/stock/expiring/count"]);
      expect(new Headers(fetchMock.mock.calls[0][1]!.headers).get("X-Background-Poll")).toBe("1");
      cleanup();
      count = 0;
      renderShell(["stock.view"]);
      await new Promise((r) => setTimeout(r, 20));
      expect(screen.getByRole("link", { name: "Expiry dates" })).toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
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

describe("Shell menu groups", () => {
  const all = MENU.flatMap((g) => g.entries.flatMap((e) => (typeof e.permission === "string" ? [e.permission] : "all" in e.permission ? [...e.permission.all] : [...e.permission])));
  const headings = () => within(screen.getByRole("navigation")).getAllByRole("list").map((l) => l.getAttribute("aria-labelledby")!)
    .map((id) => document.getElementById(id)!.textContent);

  it("puts the entries under headed groups, in this order", () => {
    renderShell(all);
    expect(headings()).toEqual(["Catalogue", "Prices", "Stock", "Buying", "Customers", "Reports", "Settings"]);
    const buying = screen.getByRole("list", { name: "Buying" });
    expect(within(buying).getAllByRole("link").map((l) => l.textContent)).toEqual(["Purchase orders", "Deliveries", "Reorder suggestions", "Suppliers", "Returned to suppliers", "Supply file"]);
  });

  it("leaves out a group without a visible entry", () => {
    renderShell(["stock.view"]);
    expect(headings()).toEqual(["Stock"]);
  });

  it.each(["suppliers.manage", "purchase_orders.manage", "goods_in.receive"])("shows Suppliers with %s", (permission) => {
    renderShell([permission]);
    expect(screen.getByRole("link", { name: "Suppliers" })).toBeInTheDocument();
    expect(Boolean(screen.queryByRole("link", { name: "Supply file" }))).toBe(permission === "suppliers.manage");
  });

  it("shows Categories only to those who may both see and edit the catalogue", () => {
    renderShell(["catalogue.edit", "stock.view"]);
    expect(screen.queryByRole("link", { name: "Categories" })).toBeNull();
    cleanup();
    renderShell(["catalogue.edit", "catalogue.view"]);
    expect(screen.getByRole("link", { name: "Categories" })).toBeInTheDocument();
  });

  it("finds one entry for a page: the longest address above it", () => {
    const at = (path: string) => currentEntry(["/stock", "/stock/expiry", "/reports/z"], path);
    expect(at("/stock/expiry")).toBe("/stock/expiry");
    expect(at("/stock/expiry/5")).toBe("/stock/expiry");
    expect(at("/stock/5")).toBe("/stock");
    expect(at("/stocks")).toBeUndefined();
    expect(at("/reports")).toBeUndefined();
  });

  it("marks the entry of the page and of the pages under it", () => {
    renderShell(all, {}, "/suppliers/v1");
    expect(screen.getAllByRole("link", { current: "page" }).map((l) => l.textContent)).toEqual(["Suppliers"]);
  });

  it("has every address once", () => {
    const to = MENU.flatMap((g) => g.entries.map((e) => e.to));
    expect(new Set(to).size).toBe(to.length);
  });
});

describe("Shell menu drawer", () => {
  const button = () => screen.getByRole("button", { name: "Menu", hidden: true });
  const drawer = () => screen.queryByRole("dialog", { name: "Menu" });
  const permissions = ["catalogue.view", "stock.view"];

  it("opens and closes with the keyboard, and gives the focus back", async () => {
    renderShell(permissions);
    button().focus();
    expect(button()).toHaveAttribute("aria-expanded", "false");
    await userEvent.keyboard("{Enter}");
    expect(drawer()).toContainElement(document.activeElement as HTMLElement);
    expect(button()).toHaveAttribute("aria-expanded", "true");
    // one menu at a time for a screen reader: the page behind is hidden
    expect(screen.getAllByRole("navigation")).toHaveLength(1);
    await userEvent.keyboard("{Escape}");
    expect(drawer()).toBeNull();
    expect(button()).toHaveFocus();
  });

  it("scrolls to the page's own entry once the drawer is on the page", async () => {
    const seen: [string | null, boolean][] = [];
    Element.prototype.scrollIntoView = function (this: Element) {
      seen.push([this.textContent, this.isConnected]);
    };
    try {
      renderShell(permissions);
      seen.length = 0;
      await userEvent.click(button());
      expect(seen).toEqual([["Products", true]]);
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView;
    }
  });

  it("keeps the focus inside, both ways", async () => {
    renderShell(permissions);
    await userEvent.click(button());
    const items = within(drawer()!).getAllByRole("link");
    const first = within(drawer()!).getByRole("button", { name: "Close" });
    items[items.length - 1].focus();
    await userEvent.tab();
    expect(first).toHaveFocus();
    await userEvent.tab({ shift: true });
    expect(items[items.length - 1]).toHaveFocus();
  });

  it("closes on an entry, also the one of this page", async () => {
    renderShell(permissions);
    for (const name of ["Stock", "Stock"]) {
      await userEvent.click(button());
      await userEvent.click(within(drawer()!).getByRole("link", { name }));
      expect(drawer()).toBeNull();
      expect(button()).toHaveFocus();
    }
  });

  it("closes on the backdrop, not on a click inside", async () => {
    renderShell(permissions);
    await userEvent.click(button());
    await userEvent.click(within(drawer()!).getByText("Catalogue"));
    expect(drawer()).not.toBeNull();
    await userEvent.click(drawer()!.parentElement!);
    expect(drawer()).toBeNull();
  });
});
