import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { formatMoney } from "../../lib/format";
import { ProductListPage } from "./ProductListPage";
import { product, renderAt } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
});

const routes = <Route path="/products" element={<ProductListPage />} />;

describe("ProductListPage", () => {
  it("shows formatted prices, and a dash when there is no price", async () => {
    mocked.mockResolvedValue({
      items: [product(), product({ id: "p2", sku: "TEA", name: { en: "Tea" }, barcodes: [], current_price_minor: null })],
      next_cursor: null,
    });
    renderAt("/products", routes, ["catalogue.view"]);
    await screen.findByText("MILK1");
    const rows = screen.getAllByRole("row");
    expect(within(rows[1]).getByText(formatMoney(1250, 2, "USD", "en"))).toBeInTheDocument();
    expect(within(rows[1]).getByText("6001234567890")).toBeInTheDocument();
    const tea = within(rows[2]).getAllByText("—");
    expect(tea).toHaveLength(2); // no barcode, no price
    expect(screen.queryByRole("button", { name: "New product" })).toBeNull();
  });

  it("offers New product to catalogue editors", async () => {
    mocked.mockResolvedValue({ items: [], next_cursor: null });
    renderAt("/products", routes, ["catalogue.view", "catalogue.edit"]);
    expect(await screen.findByRole("button", { name: "New product" })).toBeInTheDocument();
  });

  it("debounces search and follows next_cursor on Load more", async () => {
    mocked.mockImplementation(async (path: string) =>
      path.includes("after=c1")
        ? { items: [product({ id: "p2", sku: "B2" })], next_cursor: null }
        : { items: [product()], next_cursor: "c1" },
    );
    renderAt("/products", routes, ["catalogue.view"]);
    await screen.findByText("MILK1");
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    await screen.findByText("B2");
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();

    const before = mocked.mock.calls.length;
    await userEvent.type(screen.getByLabelText(/Search/), "mil");
    expect(mocked.mock.calls.length).toBe(before); // still inside the 250 ms window
    await waitFor(() => expect(mocked.mock.calls.length).toBe(before + 1), { timeout: 1500 });
    expect(mocked.mock.calls[before][0]).toContain("search=mil");

    await userEvent.selectOptions(screen.getByLabelText("Status"), "discontinued");
    await waitFor(() => expect(String(mocked.mock.lastCall![0])).toContain("status=discontinued"));
  });
});
