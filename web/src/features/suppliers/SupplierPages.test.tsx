import { act, screen, waitFor, within } from "@testing-library/react";
import { onlineManager } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { initI18n } from "../../i18n";
import { product, renderAt } from "../products/testUtils";
import { SupplierListPage } from "./SupplierListPage";
import { SupplierPage } from "./SupplierPage";
import { supplyKey } from "../goods-in/receiptData";
import { offer, supplier, supply } from "./testData";
import type { Offer } from "./types";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
});

const AT = "2026-12-18T10:00:00Z"; // of the rows in testData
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
      ["/api/suppliers/v1/products/p1", { supplier_sku: null, pack_size: 24, case_barcode: "15000000000010", expected_updated_at: AT }],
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
      ["/api/suppliers/v1/products/p2", { supplier_sku: null, pack_size: 12_500, case_barcode: null, pack_cost_minor: 2000, expected_updated_at: null }],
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
      supplier_sku: "AC-1", pack_size: 24, case_barcode: "15000000000010", pack_cost_minor: null, is_preferred: false, expected_updated_at: AT,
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

describe("a supplier product changed by someone else (R65)", () => {
  const LATER = "2026-12-18T11:00:00Z";
  const changed = (current: Offer | null) => new ApiError(409, "offer_changed", "x", { current });
  /** Each PUT gets the next answer. */
  function puts(...answers: (Offer | ApiError)[]) {
    backend((_, init) => {
      if (init.method !== "PUT") return undefined;
      const next = answers.shift()!;
      if (next instanceof ApiError) throw next;
      return next;
    });
  }
  const save = async () => userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
  const cell = (dialog: HTMLElement, name: RegExp) => within(within(dialog).getByRole("row", { name })).getAllByRole("cell").map((c) => c.textContent);
  const newer = offer({ pack_size: 12, pack_cost_minor: 700, unit_cost_micro: 58_333_333, updated_at: LATER });

  async function editSku() {
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    const sku = screen.getByLabelText("Supplier's product code");
    await userEvent.clear(sku);
    await userEvent.type(sku, "NEW-1");
    await save();
    await screen.findByText(/changed this while you were editing/);
    return screen.getByRole("dialog");
  }

  it("shows what differs, and saves the user's own values as a whole only when told to", async () => {
    puts(changed(newer), offer());
    const dialog = await editSku();
    expect(cell(dialog, /Pack size/)).toEqual(["Pack size", "12", "24"]);
    expect(cell(dialog, /Pack cost/)).toEqual(["Pack cost", "$7.00", "$10.00"]);
    expect(cell(dialog, /Supplier's item code/)).toEqual(["Supplier's item code", "AC-1", "NEW-1"]);
    expect(within(dialog).queryByRole("row", { name: /Case barcode/ })).toBeNull();
    expect(within(dialog).getByRole("alert")).toHaveFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save my values" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    // the cost goes along although it was not touched: it belongs to this pack size
    expect(sent("PUT")[1][1]).toEqual({
      supplier_sku: "NEW-1", pack_size: 24, case_barcode: "15000000000010", pack_cost_minor: 1000, expected_updated_at: LATER,
    });
  });

  it("goes on from the stored values when the user takes those", async () => {
    puts(changed(newer), offer());
    const dialog = await editSku();
    await userEvent.click(within(dialog).getByRole("button", { name: "Use the stored values" }));
    expect(within(dialog).getByLabelText("Pieces in one pack")).toHaveValue("12");
    expect(within(dialog).getByLabelText("Cost of one pack (USD)")).toHaveValue("7.00");
    expect(within(dialog).getByLabelText("Supplier's product code")).toHaveValue("AC-1");
    expect(sent("PUT")).toHaveLength(1);
    await userEvent.type(within(dialog).getByLabelText("Supplier's product code"), "x");
    await save();
    await waitFor(() => expect(sent("PUT")[1][1]).toEqual({
      supplier_sku: "AC-1x", pack_size: 12, case_barcode: "15000000000010", expected_updated_at: LATER,
    }));
  });

  it("asks again when it changed once more", async () => {
    puts(changed(newer), changed(offer({ pack_size: 6, updated_at: "2026-12-18T12:00:00Z" })));
    const dialog = await editSku();
    await userEvent.click(within(dialog).getByRole("button", { name: "Save my values" }));
    await waitFor(() => expect(cell(dialog, /Pack size/)).toEqual(["Pack size", "6", "24"]));
  });

  it("offers to add it again when it was removed", async () => {
    puts(changed(null), offer());
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    await userEvent.type(screen.getByLabelText("Supplier's product code"), "x");
    await save();
    expect(await screen.findByText(/removed this from the supplier/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Use the stored values" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Add it again" }));
    await waitFor(() => expect(sent("PUT")[1][1]).toEqual({
      supplier_sku: "AC-1x", pack_size: 24, case_barcode: "15000000000010", pack_cost_minor: 1000, is_preferred: true, expected_updated_at: null,
    }));
  });

  it("is done when the stored row is what was sent: an earlier answer got lost", async () => {
    puts(new ApiError(0, "network_error", "gone"), changed(offer({ supplier_sku: "NEW-1", updated_at: LATER })));
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    await userEvent.clear(screen.getByLabelText("Supplier's product code"));
    await userEvent.type(screen.getByLabelText("Supplier's product code"), "NEW-1");
    await save();
    await screen.findByRole("alert");
    await save();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("does not take a row for saved whose cost is not the one on the form", async () => {
    // someone stored the same new pack size, without a cost
    puts(changed(offer({ pack_size: 12, pack_cost_minor: null, unit_cost_micro: null, updated_at: LATER })), offer());
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    const pack = screen.getByLabelText("Pieces in one pack");
    await userEvent.clear(pack);
    await userEvent.type(pack, "12");
    await save();
    await screen.findByText(/changed this while you were editing/);
    expect(sent("PUT")[0][1]).toMatchObject({ pack_size: 12, pack_cost_minor: 1000 });
    expect(cell(screen.getByRole("dialog"), /Pack cost/)).toEqual(["Pack cost", "—", "$10.00"]);
  });

  it("says nothing of costs without costs.view, and keeps the stored pack size", async () => {
    const hidden = { pack_cost_minor: null, unit_cost_micro: null };
    let answers = 0;
    backend((path, init) => {
      if (path.startsWith("/api/suppliers/v1/products?")) return { items: [offer(hidden)], next_cursor: null };
      if (init.method !== "PUT") return undefined;
      if (answers++ === 0) throw changed({ ...newer, ...hidden });
      return offer(hidden);
    });
    renderAt("/suppliers/v1", routes, ["suppliers.manage", "catalogue.view"]);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    await userEvent.type(screen.getByLabelText("Supplier's product code"), "x");
    await save();
    await screen.findByText(/changed this while you were editing/);
    expect(document.body).not.toHaveTextContent(/cost/i);
    expect(screen.queryByRole("row", { name: /Pack size/ })).toBeNull();
    expect(screen.getByText("The pack size is now 12. It was 24.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save my values" }));
    await waitFor(() => expect(sent("PUT")[1][1]).toEqual({
      supplier_sku: "AC-1x", pack_size: 12, case_barcode: "15000000000010", expected_updated_at: LATER,
    }));
  });
});

describe("focus and refetches", () => {
  it("moves the focus to the faulty field", async () => {
    backend((_, init) => {
      if (init.method === "PUT") throw new ApiError(422, "phone_invalid", "x");
    });
    renderAt("/suppliers/v1", routes, MANAGER);
    const lead = await screen.findByLabelText("Lead time in days");
    await userEvent.clear(lead);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(lead).toHaveFocus());
    expect(lead).toHaveAttribute("aria-invalid", "true");
    await userEvent.type(lead, "3");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByLabelText("Phone")).toHaveFocus());
    expect(screen.getByLabelText("Phone")).toHaveAttribute("aria-invalid", "true");
    expect(lead).not.toHaveAttribute("aria-invalid");
  });

  it("does so in the dialog, also for a second try with the same mistake", async () => {
    backend();
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    const pack = screen.getByLabelText("Pieces in one pack");
    await userEvent.clear(pack);
    for (let i = 0; i < 2; i++) {
      await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
      await waitFor(() => expect(pack).toHaveFocus());
    }
  });

  it("moves on to the heading when the removed row takes its button away", async () => {
    let gone = false;
    backend((path, init) => {
      if (init.method === "DELETE") {
        gone = true;
        return { product_id: "p1", preferred_supplier_id: null };
      }
      if (gone && path.startsWith("/api/suppliers/v1/products?")) return { items: [], next_cursor: null };
    });
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Remove MILK1" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await screen.findByText("No products yet");
    expect(screen.getByRole("heading", { name: "Products from this supplier" })).toHaveFocus();
  });

  it("goes back to the search after a product was added", async () => {
    backend((_, init) => (init.method === "PUT" ? offer() : undefined));
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.type(await screen.findByLabelText("Add a product"), "rice");
    await userEvent.click(await screen.findByRole("button", { name: /RICE/ }));
    await screen.findByRole("dialog");
    await userEvent.keyboard("{Escape}");
    expect(screen.getByLabelText("Add a product")).toHaveFocus();
  });

  it("a failed refetch leaves the form and what was typed", async () => {
    let fails = false;
    backend((path) => {
      if (fails && path === "/api/suppliers/v1") throw new ApiError(400, "conflict", "x");
    });
    const { queryClient } = renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.type(await screen.findByLabelText("Notes"), "typed");
    fails = true;
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: ["suppliers", "detail"] });
      await new Promise((r) => setTimeout(r, 20)); // the page hears of it a moment later
    });
    expect(queryClient.getQueryState(["suppliers", "detail", "v1"])?.status).toBe("error");
    expect(screen.getByLabelText("Notes")).toHaveValue("typed");
  });
});

describe("what else a save touches", () => {
  afterEach(() => onlineManager.setOnline(true));
  const known = (view: ReturnType<typeof renderAt>) => {
    view.queryClient.setQueryData(supplyKey("p1"), supply());
    return () => view.queryClient.getQueryState(supplyKey("p1"))!.isInvalidated;
  };

  it("a changed or removed product is read again by the page that receives goods", async () => {
    backend((_, init) => (init.method ? offer() : undefined));
    const view = renderAt("/suppliers/v1", routes, MANAGER);
    let old = known(view);
    await userEvent.click(await screen.findByRole("button", { name: "Edit MILK1" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(old()).toBe(true));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    old = known(view);
    expect(old()).toBe(false);
    await userEvent.click(screen.getByRole("button", { name: "Remove MILK1" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(old()).toBe(true));
  });

  it("without a connection a save does not wait in silence, and it has a time limit", async () => {
    backend((_, init) => {
      if (init.method) throw new ApiError(0, "network_error", "x");
    });
    renderAt("/suppliers/v1", routes, MANAGER);
    await userEvent.type(await screen.findByLabelText("Notes"), "Closed on Friday");
    await screen.findByRole("button", { name: "Edit MILK1" });
    onlineManager.setOnline(false);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/server/i);
    await userEvent.click(screen.getByRole("button", { name: "Edit MILK1" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Save" }));
    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent(/server/i);
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Back" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove MILK1" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(sent("DELETE")).toHaveLength(1));
    expect(sent("PUT")).toHaveLength(2);
    for (const [path, init] of mocked.mock.calls) if (init?.method) expect(init.signal, path).toBeDefined();
  });
});
