import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { initI18n } from "../../i18n";
import { product, renderAt } from "../products/testUtils";
import { SupplierListPage } from "./SupplierListPage";
import { SupplierPage } from "./SupplierPage";
import { offer, supplier, supply } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
});

const MANAGER = ["suppliers.manage", "costs.view", "catalogue.view"];
const routes = (
  <>
    <Route path="/suppliers" element={<SupplierListPage />} />
    <Route path="/suppliers/new" element={<SupplierPage />} />
    <Route path="/suppliers/:id" element={<SupplierPage />} />
  </>
);

function backend(extra: (path: string, init: ApiInit) => unknown = () => undefined) {
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    if (path.startsWith("/api/suppliers?")) return { items: [supplier(), supplier({ id: "v2", code: "OLD", name: "Old Co", active: false })], next_cursor: null } as never;
    if (path === "/api/suppliers/v1") return supplier() as never;
    if (path.startsWith("/api/suppliers/v1/products?")) return { items: [offer()], next_cursor: null } as never;
    if (path === "/api/products/search") return { items: [product({ id: "p2", sku: "RICE", name: { en: "Rice" }, unit_type: "weight" })], next_cursor: null } as never;
    if (path === "/api/products/p2/supply") return supply({ product_id: "p2", suppliers: [], preferred_supplier_id: null }) as never;
    throw new Error(`unmocked ${init.method ?? "GET"} ${path}`);
  });
}
const sent = (method: string) => mocked.mock.calls.filter((c) => (c[1] as ApiInit | undefined)?.method === method)
  .map((c) => [c[0], (c[1] as ApiInit).json]);

describe("supplier list", () => {
  it("lists suppliers by code and marks the inactive", async () => {
    backend();
    renderAt("/suppliers", routes, MANAGER);
    expect(await screen.findByRole("link", { name: "ACME" })).toHaveAttribute("href", "/suppliers/v1");
    expect(within(screen.getByRole("row", { name: /OLD/ })).getByText("Inactive")).toBeInTheDocument();
    expect(within(screen.getByRole("row", { name: /ACME/ })).queryByText("Inactive")).toBeNull();
    expect(screen.getByRole("link", { name: "New supplier" })).toHaveAttribute("href", "/suppliers/new");
  });

  it("loads more, and offers no new supplier without suppliers.manage", async () => {
    backend((path) => {
      if (path.includes("cursor=ACME")) return { items: [supplier({ id: "v3", code: "ZED" })], next_cursor: null };
      if (path.startsWith("/api/suppliers?")) return { items: [supplier()], next_cursor: "ACME" };
    });
    renderAt("/suppliers", routes, ["goods_in.receive"]);
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("link", { name: "ZED" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "New supplier" })).toBeNull();
  });
});

describe("supplier form", () => {
  it("creates a supplier; contact details travel in the body only", async () => {
    backend((path, init) => (init.method === "POST" && path === "/api/suppliers" ? supplier() : undefined));
    renderAt("/suppliers/new", routes, MANAGER);
    await userEvent.type(screen.getByLabelText("Code"), "acme");
    await userEvent.type(screen.getByLabelText("Name"), "Acme Foods");
    await userEvent.type(screen.getByLabelText("Phone"), "+9647700000001");
    await userEvent.click(screen.getByRole("button", { name: "Create supplier" }));
    expect(await screen.findByRole("heading", { name: "Acme Foods" })).toBeInTheDocument();
    expect(sent("POST")).toEqual([["/api/suppliers", {
      code: "acme", name: "Acme Foods", contact_name: null, phone: "+9647700000001", email: null,
      address: null, notes: null, lead_time_days: 1, active: true,
    }]]);
    for (const [path] of mocked.mock.calls) expect(path).not.toMatch(/964/);
  });

  it("saves what was changed over what is stored now, not over what the page loaded", async () => {
    let stored = supplier();
    backend((path, init) => {
      if (path !== "/api/suppliers/v1") return undefined;
      if (init.method === "PUT") stored = { ...stored, ...(init.json as object) };
      return stored;
    });
    renderAt("/suppliers/v1", routes, MANAGER);
    const notes = await screen.findByLabelText("Notes");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    stored = supplier({ phone: "+9647711111111" }); // someone else, meanwhile
    await userEvent.type(notes, "Closed on Friday");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText("Saved");
    expect(sent("PUT")[0][1]).toMatchObject({ code: "ACME", phone: "+9647711111111", notes: "Closed on Friday" });
    expect(sent("PUT")[0][1]).not.toHaveProperty("id");
  });

  it("is deactivated, never deleted", async () => {
    backend((_, init) => (init.method === "PUT" ? supplier({ active: false }) : undefined));
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByLabelText("Active"));
    expect(screen.getByText(/not the preferred supplier of any product/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent("PUT")[0][1]).toMatchObject({ active: false }));
    expect(screen.queryByRole("button", { name: /Delete/ })).toBeNull();
  });

  it("refuses a lead time that is not a whole number, and shows the server's refusals", async () => {
    backend((_, init) => {
      if (init.method === "POST") throw new ApiError(409, "supplier_code_taken", "x");
    });
    renderAt("/suppliers/new", routes, MANAGER);
    await userEvent.type(screen.getByLabelText("Code"), "A");
    await userEvent.type(screen.getByLabelText("Name"), "A");
    await userEvent.clear(screen.getByLabelText("Lead time in days"));
    await userEvent.type(screen.getByLabelText("Lead time in days"), "1.5");
    await userEvent.click(screen.getByRole("button", { name: "Create supplier" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("0 to 365 days");
    expect(sent("POST")).toEqual([]);
    await userEvent.clear(screen.getByLabelText("Lead time in days"));
    await userEvent.type(screen.getByLabelText("Lead time in days"), "3");
    await userEvent.click(screen.getByRole("button", { name: "Create supplier" }));
    expect(await screen.findByText("That supplier code is already in use")).toBeInTheDocument();
  });

  it("is read-only without suppliers.manage", async () => {
    backend();
    renderAt("/suppliers/v1", routes, ["goods_in.receive"]);
    expect(await screen.findByLabelText("Name")).toBeDisabled();
    expect(await screen.findByText("MILK1")).toBeInTheDocument();
    for (const name of ["Save", "Edit MILK1", "Remove MILK1"]) expect(screen.queryByRole("button", { name })).toBeNull();
    expect(screen.queryByLabelText("Add a product")).toBeNull();
  });
});

describe("what a supplier sells", () => {
  it("shows pack size, pack cost and unit cost", async () => {
    backend();
    renderAt("/suppliers/v1", routes, MANAGER);
    const row = await screen.findByRole("row", { name: /MILK1/ });
    expect(row).toHaveTextContent("$10.00");
    expect(row).toHaveTextContent("$0.4167");
    expect(row).toHaveTextContent("15000000000010");
    expect(within(row).getByText("Preferred")).toBeInTheDocument();
  });

  it("has no trace of costs without costs.view, and leaves pack sizes and removal alone", async () => {
    backend((path, init) => {
      if (path.startsWith("/api/suppliers/v1/products?")) return { items: [offer({ pack_cost_minor: null, unit_cost_micro: null })], next_cursor: null };
      if (init.method === "PUT") return offer();
    });
    renderAt("/suppliers/v1", routes, ["suppliers.manage", "catalogue.view"]);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    expect(document.body).not.toHaveTextContent(/cost/i);
    expect(screen.queryByRole("button", { name: "Remove MILK1", hidden: true })).toBeNull();
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).queryByLabelText(/Pieces in one pack/)).toBeNull();
    await userEvent.clear(within(dialog).getByLabelText("Supplier's product code"));
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent("PUT")).toEqual([
      ["/api/suppliers/v1/products/p1", { supplier_sku: null, pack_size: 24, case_barcode: "15000000000010" }],
    ]));
  });

  it("adds a weighed product by its weight in kg, with the cost per kg as it is typed", async () => {
    backend((_, init) => (init.method === "PUT" ? offer() : undefined));
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.type(await screen.findByLabelText("Add a product"), "rice");
    await userEvent.click(await screen.findByRole("button", { name: /RICE/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Weight of one pack, in kg"), "12.5");
    await userEvent.type(within(dialog).getByLabelText("Cost of one pack (USD)"), "20.00");
    expect(within(dialog).getByText("Cost per kg: $1.60")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent("PUT")).toEqual([
      ["/api/suppliers/v1/products/p2", { supplier_sku: null, pack_size: 12_500, case_barcode: null, pack_cost_minor: 2000 }],
    ]));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("opens the stored row when the product added is already sold by this supplier", async () => {
    backend((path) => (path === "/api/products/p2/supply"
      ? supply({ product_id: "p2", suppliers: [offer({ product_id: "p2", sku: "RICE", unit_type: "weight", pack_size: 5000, supplier_sku: "R-5" })] })
      : undefined));
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.type(await screen.findByLabelText("Add a product"), "rice");
    await userEvent.click(await screen.findByRole("button", { name: /RICE/ }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText("Weight of one pack, in kg")).toHaveValue("5");
    expect(within(dialog).getByLabelText("Supplier's product code")).toHaveValue("R-5");
  });

  it("sends only a changed cost and choice; an emptied cost is unknown, not zero", async () => {
    backend((_, init) => (init.method === "PUT" ? offer() : undefined));
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    await userEvent.clear(screen.getByLabelText("Cost of one pack (USD)"));
    await userEvent.click(screen.getByLabelText("Preferred supplier for this product"));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent("PUT")[0][1]).toEqual({
      supplier_sku: "AC-1", pack_size: 24, case_barcode: "15000000000010", pack_cost_minor: null, is_preferred: false,
    }));
  });

  it.each([
    [{ kind: "case", reason: "product" }, /belongs to a case of another product/],
    [{ kind: "case", reason: "pack_size" }, /with a different pack size/],
    [{ kind: "product" }, /barcode of a product/],
    [{ kind: "member_card" }, /already used by another item or card/],
  ])("explains why a case barcode is refused: %j", async (details, text) => {
    backend((_, init) => {
      if (init.method === "PUT") throw new ApiError(409, "code_in_use", "x", details);
    });
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    // a scanner ends with Enter: that must not send the form
    await userEvent.type(screen.getByLabelText("Barcode on the case"), "{Enter}");
    expect(sent("PUT")).toEqual([]);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByLabelText("Barcode on the case")).toHaveAttribute("aria-invalid", "true");
  });

  it.each([["0", "pieces"], ["1.5", "pieces"], ["1000001", "pieces"]])("refuses a pack of %s %s", async (size) => {
    backend();
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    const box = screen.getByLabelText("Pieces in one pack");
    await userEvent.clear(box);
    await userEvent.type(box, size);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("1 to 1,000,000");
    expect(sent("PUT")).toEqual([]);
  });

  it("an inactive supplier cannot be made preferred here", async () => {
    backend((path) => {
      if (path === "/api/suppliers/v1") return supplier({ active: false });
      if (path.startsWith("/api/suppliers/v1/products?")) return { items: [offer({ supplier_active: false, is_preferred: false })], next_cursor: null };
    });
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    expect(screen.getByLabelText("Preferred supplier for this product")).toBeDisabled();
  });

  it("asks before it removes a product", async () => {
    backend((_, init) => (init.method === "DELETE" ? { product_id: "p1", preferred_supplier_id: null } : undefined));
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Remove MILK1" }));
    expect(sent("DELETE")).toEqual([]);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(sent("DELETE")).toEqual([["/api/suppliers/v1/products/p1", undefined]]));
  });
});
