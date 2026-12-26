import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { ProductDetailPage } from "./ProductDetailPage";
import { product, renderAt, STORE } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const future = new Date(Date.now() + 86_400_000).toISOString();
const past = new Date(Date.now() - 86_400_000).toISOString();
const price = (id: string, over: Record<string, unknown> = {}) => ({
  id, amount_minor: 1000, effective_from: past, effective_to: null, created_at: past,
  created_by_username: "mona", cancelled_at: null, ...over,
});
const PRICES = {
  current: price("pr1"),
  history: [
    price("pr1"),
    price("pr2", { amount_minor: 1500, effective_from: future }),
    price("pr3", { amount_minor: 1700, effective_from: future, cancelled_at: past }),
  ],
};

function backend(extra: (path: string, init?: RequestInit & { json?: unknown }) => unknown = () => undefined) {
  mocked.mockImplementation(async (path: string, init?: RequestInit & { json?: unknown }) => {
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    if (path === "/api/products/p1") return product() as never;
    if (path === "/api/products/p1/prices") return PRICES as never;
    if (path === "/api/categories") return [] as never;
    if (path === "/api/tax-classes") return [{ code: "STD", name: "Standard" }, { code: "ZERO", name: "Zero" }] as never;
    throw new Error(`unmocked ${path}`);
  });
}
beforeEach(() => {
  mocked.mockReset();
});

const routes = (
  <>
    <Route path="/products/new" element={<ProductDetailPage />} />
    <Route path="/products/:id" element={<ProductDetailPage />} />
  </>
);
const EDITOR = ["catalogue.view", "catalogue.edit", "prices.edit"];
const storeWith = (currency_exponent: number) => ({
  me: {
    id: "u1", username: "m", display_name: "Mona", role: "manager", permissions: EDITOR,
    store: { ...STORE, currency_exponent },
  },
});

describe("price panel", () => {
  it("posts the typed amount string with null dates", async () => {
    backend((path, init) => (init?.method === "POST" && path.endsWith("/prices") ? price("new") : undefined));
    renderAt("/products/p1", routes, EDITOR);
    await userEvent.type(await screen.findByLabelText("Amount"), "12.50");
    await userEvent.click(screen.getByRole("button", { name: "Schedule price" }));
    await waitFor(() =>
      expect(mocked).toHaveBeenCalledWith("/api/products/p1/prices", {
        method: "POST",
        json: { amount: "12.50", effective_from: null, effective_to: null },
      }),
    );
  });

  it("converts datetime-local values to ISO with an offset", async () => {
    backend((_path, init) => (init?.method === "POST" ? price("new") : undefined));
    renderAt("/products/p1", routes, EDITOR);
    await userEvent.type(await screen.findByLabelText("Amount"), "3");
    await userEvent.type(screen.getByLabelText(/Effective from/), "2030-01-02T03:04");
    await userEvent.click(screen.getByRole("button", { name: "Schedule price" }));
    await waitFor(() => {
      const call = mocked.mock.calls.find((c) => (c[1] as { method?: string } | undefined)?.method === "POST")!;
      expect((call[1] as { json: { effective_from: string } }).json.effective_from).toMatch(
        /^2030-01-02T03:04:00[+-]\d{2}:\d{2}$/,
      );
    });
  });

  it("shows the translated message for a 422 invalid_amount", async () => {
    backend((_path, init) => {
      if (init?.method === "POST") throw new ApiError(422, "invalid_amount", "server words", null);
    });
    renderAt("/products/p1", routes, EDITOR);
    await userEvent.type(await screen.findByLabelText("Amount"), "abc");
    await userEvent.click(screen.getByRole("button", { name: "Schedule price" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Enter a price of zero or more/);
    expect(alert).not.toHaveTextContent("server words");
    expect(screen.getByLabelText("Amount")).toHaveAttribute("aria-invalid", "true");
  });

  it.each([
    ["effective_in_past", ["Effective from (optional)"], ["Effective until (optional)"]],
    ["invalid_period", ["Effective from (optional)", "Effective until (optional)"], []],
  ])("marks the date fields invalid for %s", async (code, invalid, valid) => {
    backend((_path, init) => {
      if (init?.method === "POST") throw new ApiError(422, code, "x", null);
    });
    renderAt("/products/p1", routes, EDITOR);
    await userEvent.type(await screen.findByLabelText("Amount"), "5");
    await userEvent.click(screen.getByRole("button", { name: "Schedule price" }));
    await screen.findByRole("alert");
    for (const l of invalid) expect(screen.getByLabelText(l)).toHaveAttribute("aria-invalid", "true");
    for (const l of valid) expect(screen.getByLabelText(l)).not.toHaveAttribute("aria-invalid");
    expect(screen.getByLabelText("Amount")).not.toHaveAttribute("aria-invalid");
  });

  it.each([
    [0, "1500"],
    [2, "12.50"],
    [3, "1.250"],
  ])("gives an amount example in the store's own decimals (exponent %i: %s)", async (exponent, example) => {
    backend();
    renderAt("/products/p1", routes, EDITOR, storeWith(exponent));
    await screen.findByLabelText("Amount");
    const hint = screen.getByText(/Type the price as shown on the shelf/);
    expect(hint).toHaveTextContent(`for example ${example}`);
    expect(hint).toHaveTextContent(/without thousands separators/);
  });

  it("never mentions minor units in the invalid amount message (en and ar)", async () => {
    const en = (await import("../../i18n/locales/en.json")).default.errors.invalid_amount;
    const ar = (await import("../../i18n/locales/ar.json")).default.errors.invalid_amount;
    expect(en).not.toMatch(/minor/i);
    expect(ar).not.toMatch(/وحدة صغرى/);
  });

  it("says the date fields use the browser's time zone", async () => {
    backend();
    renderAt("/products/p1", routes, EDITOR);
    await screen.findByLabelText("Amount");
    expect(screen.getAllByText(/Times use this browser's time zone/)).toHaveLength(2);
  });

  it("offers Cancel only on future, uncancelled prices, and only with prices.edit", async () => {
    backend();
    const { unmount } = renderAt("/products/p1", routes, EDITOR);
    await screen.findByText("Cancelled");
    const buttons = screen.getAllByRole("button", { name: "Cancel" });
    expect(buttons).toHaveLength(1);
    expect(within(buttons[0].closest("tr")!).getByText("$15.00")).toBeInTheDocument();
    expect(screen.getByText("$17.00").tagName).toBe("DEL"); // cancelled entries are struck through
    unmount();

    renderAt("/products/p1", routes, ["catalogue.view", "catalogue.edit"]);
    await screen.findByText("Cancelled");
    expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(screen.queryByLabelText("Amount")).toBeNull();
  });

  it("cancels a future price", async () => {
    backend((path) => (path === "/api/prices/pr2/cancel" ? price("pr2", { cancelled_at: past }) : undefined));
    renderAt("/products/p1", routes, EDITOR);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(mocked).toHaveBeenCalledWith("/api/prices/pr2/cancel", { method: "POST" }));
  });
});

describe("product form", () => {
  it("is read-only without catalogue.edit", async () => {
    backend();
    renderAt("/products/p1", routes, ["catalogue.view"]);
    const brand = await screen.findByLabelText("Brand");
    expect(brand).toBeDisabled();
    expect(screen.getByLabelText("Name (en)")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.queryByLabelText("Barcode")).toBeNull();
    expect(screen.getByLabelText("Name (en)")).toHaveAttribute("dir", "auto");
  });

  it("patches only the changed fields and shows API errors inline", async () => {
    backend((_path, init) => {
      if (init?.method === "PATCH") throw new ApiError(409, "sku_taken", "dup", null);
    });
    renderAt("/products/p1", routes, EDITOR);
    const brand = await screen.findByLabelText("Brand");
    await userEvent.clear(brand);
    await userEvent.type(brand, "Farm");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That SKU is already in use");
    expect(mocked).toHaveBeenCalledWith("/api/products/p1", { method: "PATCH", json: { brand: "Farm" } });
  });

  it("disables Save and sends no request while the form matches the product", async () => {
    backend();
    renderAt("/products/p1", routes, EDITOR);
    const save = await screen.findByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Brand"), "x");
    expect(save).toBeEnabled();
    await userEvent.type(screen.getByLabelText("Brand"), "{Backspace}");
    expect(save).toBeDisabled();
    expect(mocked.mock.calls.some((c) => (c[1] as { method?: string } | undefined)?.method === "PATCH")).toBe(false);
  });

  it("compares trimmed names, and re-syncs the form from the saved product", async () => {
    let stored = product();
    backend((path, init) => {
      if (init?.method === "PATCH") {
        stored = product({ name: { en: "Whole Milk", ar: "حليب" } });
        return stored;
      }
      if (path === "/api/products/p1") return stored;
    });
    renderAt("/products/p1", routes, EDITOR);
    const name = await screen.findByLabelText("Name (en)");
    // Padding around an otherwise identical name is not a change.
    await userEvent.type(name, "  ");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.clear(name);
    await userEvent.type(name, "  Whole Milk  ");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mocked).toHaveBeenCalledWith("/api/products/p1", {
        method: "PATCH",
        json: { name: { en: "Whole Milk", ar: "حليب" } },
      }),
    );
    await waitFor(() => expect(screen.getByLabelText("Name (en)")).toHaveValue("Whole Milk"));
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("a refetch bringing another user's change neither enables Save nor gets reverted", async () => {
    let stored = product();
    backend((path, init) => {
      if (init?.method === "PATCH") {
        stored = { ...stored, ...(init.json as object) };
        return stored;
      }
      if (path === "/api/products/p1") return stored;
    });
    const { queryClient } = renderAt("/products/p1", routes, EDITOR);
    const save = await screen.findByRole("button", { name: "Save" });
    // someone else changes the brand and the status; our page refetches
    stored = product({ brand: "OtherCo", status: "discontinued" });
    await queryClient.invalidateQueries({ queryKey: ["products"] });
    await waitFor(() =>
      expect(mocked.mock.calls.filter(([p]) => p === "/api/products/p1").length).toBeGreaterThanOrEqual(2),
    );
    expect(save).toBeDisabled();
    // saving one field we did change sends only that field, not our stale brand/status
    const name = screen.getByLabelText("Name (en)");
    await userEvent.clear(name);
    await userEvent.type(name, "Skimmed Milk");
    await userEvent.click(save);
    await waitFor(() =>
      expect(mocked).toHaveBeenCalledWith("/api/products/p1", {
        method: "PATCH",
        json: { name: { en: "Skimmed Milk", ar: "حليب" } },
      }),
    );
  });

  it("a failed refetch leaves the form and what was typed", async () => {
    let fails = false;
    backend((path) => {
      if (fails && path === "/api/products/p1") throw new ApiError(400, "conflict", "x", null);
    });
    const { queryClient } = renderAt("/products/p1", routes, EDITOR);
    await userEvent.type(await screen.findByLabelText("Brand"), " typed");
    fails = true;
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: ["products", "detail"] });
      await new Promise((r) => setTimeout(r, 20)); // the page hears of it a moment later
    });
    expect(queryClient.getQueryState(["products", "detail", "p1"])?.status).toBe("error");
    expect(screen.getByLabelText("Brand")).toHaveValue("Dairyco typed");
  });

  it("edits the PLU as a left-to-right numeric field and sends only it", async () => {
    backend((_path, init) => (init?.method === "PATCH" ? product({ plu: "123" }) : undefined));
    renderAt("/products/p1", routes, EDITOR);
    const plu = await screen.findByLabelText("PLU");
    expect(plu).toHaveAttribute("dir", "ltr");
    expect(plu).toHaveAttribute("inputmode", "numeric");
    await userEvent.type(plu, "123");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mocked).toHaveBeenCalledWith("/api/products/p1", { method: "PATCH", json: { plu: "123" } }),
    );
  });

  it("creates a product in create mode and requires nothing it cannot send", async () => {
    backend((_path, init) => (init?.method === "POST" ? product({ id: "p9" }) : undefined));
    renderAt("/products/new", routes, EDITOR);
    await userEvent.type(await screen.findByLabelText("SKU"), "NEW1");
    await userEvent.type(screen.getByLabelText("Name (en)"), "Bread");
    await userEvent.click(screen.getByRole("button", { name: "Create product" }));
    await waitFor(() =>
      expect(mocked).toHaveBeenCalledWith("/api/products", {
        method: "POST",
        json: { sku: "NEW1", name: { en: "Bread" }, brand: null, plu: null, category_id: null, unit_type: "each", tax_class_code: "STD", status: "active" },
      }),
    );
  });
});

describe("barcode editor", () => {
  it("adds and removes barcodes", async () => {
    backend((path, init) => (init?.method === "POST" && path.endsWith("/barcodes") ? { code: "x" } : init?.method === "DELETE" ? null : undefined));
    renderAt("/products/p1", routes, EDITOR);
    await userEvent.type(await screen.findByLabelText("Barcode"), "4006381333931");
    await userEvent.click(screen.getByRole("button", { name: "Add barcode" }));
    await waitFor(() =>
      expect(mocked).toHaveBeenCalledWith("/api/products/p1/barcodes", { method: "POST", json: { code: "4006381333931" } }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Remove barcode 6001234567890" }));
    await waitFor(() =>
      expect(mocked).toHaveBeenCalledWith("/api/products/p1/barcodes/6001234567890", { method: "DELETE" }),
    );
  });
});
