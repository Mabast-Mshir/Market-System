import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { initI18n } from "../../i18n";
import { offer, supplier, supply } from "../suppliers/testData";
import { CategoriesPage } from "./CategoriesPage";
import { SupplyPanel } from "./SupplyPanel";
import { product, renderAt } from "./testUtils";
import type { Product } from "./types";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
});

const CATEGORIES = [
  { id: "food", parent_id: null, name: { en: "Food" }, track_expiry: null },
  { id: "dairy", parent_id: "food", name: { en: "Dairy" }, track_expiry: true },
  { id: "milk", parent_id: "dairy", name: { en: "Milk" }, track_expiry: null },
];
const MANAGER = ["suppliers.manage", "costs.view", "catalogue.view", "catalogue.edit"];

function backend(extra: (path: string, init: ApiInit) => unknown = () => undefined) {
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    if (path === "/api/categories") return CATEGORIES as never;
    if (path === "/api/products/p1/supply") return supply() as never;
    if (path.startsWith("/api/suppliers?")) {
      return { items: [supplier(), supplier({ id: "v2", code: "BEST", name: "Best" }), supplier({ id: "v3", code: "OLD", name: "Old", active: false })], next_cursor: null } as never;
    }
    throw new Error(`unmocked ${init.method ?? "GET"} ${path}`);
  });
}
const show = (permissions = MANAGER, over: Record<string, unknown> = {}) =>
  renderAt("/", <Route path="/" element={<SupplyPanel product={product({ track_expiry: null, ...over }) as unknown as Product} />} />, permissions);
const puts = () => mocked.mock.calls.filter((c) => (c[1] as ApiInit | undefined)?.method === "PUT").map((c) => [c[0], (c[1] as ApiInit).json]);
const save = () => userEvent.click(screen.getByRole("button", { name: "Save levels and expiry" }));

describe("supply panel", () => {
  it("lists the suppliers with costs only for those who may see them", async () => {
    backend();
    const { unmount } = show();
    expect(await screen.findByRole("row", { name: /Acme Foods/ })).toHaveTextContent("$0.4167");
    unmount();
    mocked.mockReset();
    backend((path) => (path.endsWith("/supply") ? supply({ suppliers: [offer({ pack_cost_minor: null, unit_cost_micro: null })] }) : undefined));
    show(["goods_in.receive", "catalogue.view"]);
    await screen.findByRole("row", { name: /Acme Foods/ });
    expect(document.body).not.toHaveTextContent(/cost/i);
    expect(screen.queryByLabelText("Minimum level, in pieces")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("sends only the levels when only they changed", async () => {
    backend((_, init) => (init.method === "PUT" ? supply({ levels: { min_level: 0, reorder_level: 10 } }) : undefined));
    show();
    await userEvent.type(await screen.findByLabelText("Minimum level, in pieces"), "0");
    await userEvent.type(screen.getByLabelText("Reorder level, in pieces"), "10");
    await save();
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(puts()).toEqual([["/api/products/p1/supply", { levels: { min_level: 0, reorder_level: 10 } }]]);
  });

  it("takes the levels of a weighed product in kg", async () => {
    backend((path, init) => (path.endsWith("/supply") ? (init.method === "PUT" ? supply() : supply({ levels: { min_level: 500, reorder_level: 12_000 } })) : undefined));
    show(MANAGER, { unit_type: "weight" });
    const min = await screen.findByLabelText("Minimum level, in kg");
    expect(min).toHaveValue("0.5");
    await userEvent.clear(min);
    await userEvent.type(min, "2.25");
    await save();
    await waitFor(() => expect(puts()[0][1]).toEqual({ levels: { min_level: 2250, reorder_level: 12_000 } }));
  });

  it("wants both levels or none; none removes them", async () => {
    backend((path, init) => (path.endsWith("/supply") ? (init.method === "PUT" ? supply() : supply({ levels: { min_level: 1, reorder_level: 2 } })) : undefined));
    show();
    await userEvent.clear(await screen.findByLabelText("Minimum level, in pieces"));
    await save();
    expect(await screen.findByRole("alert")).toHaveTextContent("Give both levels");
    expect(puts()).toEqual([]);
    await userEvent.clear(screen.getByLabelText("Reorder level, in pieces"));
    await save();
    await waitFor(() => expect(puts()[0][1]).toEqual({ levels: null }));
  });

  it.each([
    ["milk", "As its category (now: yes)"],
    ["food", "As its category (now: no)"],
    [null, "As its category (now: no)"],
  ])("shows what the category decides (%s)", async (category_id, text) => {
    backend();
    show(MANAGER, { category_id });
    await waitFor(() => expect(within(screen.getByLabelText("Track expiry dates")).getAllByRole("option").map((o) => o.textContent))
      .toEqual([text, "Yes", "No"]));
  });

  it("someone who edits products only sets the expiry, and never asks for the supply", async () => {
    backend((_, init) => (init.method === "PUT" ? supply({ suppliers: null, track_expiry: false }) : undefined));
    show(["catalogue.view", "catalogue.edit"], { category_id: "milk" });
    await userEvent.selectOptions(await screen.findByLabelText("Track expiry dates"), "No");
    await save();
    await screen.findByText("Saved");
    expect(puts()).toEqual([["/api/products/p1/supply", { track_expiry: false }]]);
    expect(mocked.mock.calls.filter((c) => c[0] === "/api/products/p1/supply" && !c[1])).toEqual([]);
    expect(screen.queryByText("Suppliers")).toBeNull();
  });

  it("offers active suppliers that do not sell it yet", async () => {
    backend((_, init) => (init.method === "PUT" ? offer() : undefined));
    show();
    const choice = await screen.findByLabelText("Add a supplier");
    await within(choice).findByRole("option", { name: /BEST/ });
    expect(within(choice).queryByRole("option", { name: /ACME|OLD/ })).toBeNull();
    await userEvent.selectOptions(choice, "v2");
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Pieces in one pack"), "6");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(puts()).toEqual([
      ["/api/suppliers/v2/products/p1", { supplier_sku: null, pack_size: 6, case_barcode: null, expected_updated_at: null }],
    ]));
  });

  it("adding a supplier someone else has added meanwhile shows that row, and blanks nothing", async () => {
    const theirs = offer({ supplier_id: "v2", supplier_code: "BEST", supplier_name: "Best", pack_size: 12, is_preferred: false });
    backend((_, init) => {
      if (init.method === "PUT") throw new ApiError(409, "offer_changed", "x", { current: theirs });
    });
    show();
    await userEvent.selectOptions(await screen.findByLabelText("Add a supplier"), await screen.findByRole("option", { name: /BEST/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Pieces in one pack"), "6");
    await userEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await userEvent.click(await within(dialog).findByRole("button", { name: "Use the stored values" }));
    expect(within(dialog).getByLabelText("Pieces in one pack")).toHaveValue("12");
    expect(within(dialog).getByLabelText("Supplier's product code")).toHaveValue("AC-1");
    expect(puts()).toHaveLength(1);
  });

  it("moves the focus to the level that is missing or wrong", async () => {
    backend();
    show();
    const min = await screen.findByLabelText("Minimum level, in pieces");
    const reorder = screen.getByLabelText("Reorder level, in pieces");
    await userEvent.type(min, "3");
    await save();
    await waitFor(() => expect(reorder).toHaveFocus());
    expect(reorder).toHaveAttribute("aria-invalid", "true");
    expect(min).not.toHaveAttribute("aria-invalid");
    await userEvent.type(reorder, "2.5");
    await save();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("whole number"));
    expect(reorder).toHaveFocus();
  });

  it("says when no supplier is preferred", async () => {
    backend((path) => (path.endsWith("/supply") ? supply({ preferred_supplier_id: null, suppliers: [offer({ is_preferred: false })] }) : undefined));
    show();
    expect(await screen.findByText(/No supplier is preferred/)).toBeInTheDocument();
  });
});

describe("categories", () => {
  it("shows the setting and what applies, and saves one category", async () => {
    backend((_, init) => (init.method === "PATCH" ? { ...CATEGORIES[2], track_expiry: false } : undefined));
    renderAt("/", <Route path="/" element={<CategoriesPage />} />, MANAGER);
    const milk = await screen.findByLabelText("Track expiry dates: Food › Dairy › Milk");
    expect(within(milk).getAllByRole("option").map((o) => o.textContent)).toEqual(["As the category above (now: yes)", "Yes", "No"]);
    // nothing is above the first level
    expect(within(screen.getByLabelText("Track expiry dates: Food")).getAllByRole("option").map((o) => o.textContent))
      .toEqual(["Not set (no)", "Yes", "No"]);
    expect(screen.queryByRole("button", { name: /Save/ })).toBeNull();
    await userEvent.selectOptions(milk, "No");
    await userEvent.click(screen.getByRole("button", { name: "Save Food › Dairy › Milk" }));
    await waitFor(() => expect(mocked).toHaveBeenCalledWith("/api/categories/milk", { method: "PATCH", json: { track_expiry: false } }));
    // the button goes once it is saved: back to the choice it belonged to
    await waitFor(() => expect(milk).toHaveFocus());
  });

  it("keeps a choice made while a save is running, and saves one after the other", async () => {
    const answers: (() => void)[] = [];
    let stored: boolean | null = null;
    backend((path, init) => {
      if (path === "/api/categories") return CATEGORIES.map((c) => (c.id === "milk" ? { ...c, track_expiry: stored } : c));
      if (init.method !== "PATCH") return undefined;
      const value = (init.json as { track_expiry: boolean | null }).track_expiry;
      return new Promise((done) => answers.push(() => {
        stored = value;
        done({ ...CATEGORIES[2], track_expiry: value });
      }));
    });
    const patches = () => mocked.mock.calls.filter((c) => c[1]?.method === "PATCH").map((c) => c[1]!.json);
    renderAt("/", <Route path="/" element={<CategoriesPage />} />, MANAGER);
    const milk = await screen.findByLabelText("Track expiry dates: Food › Dairy › Milk");
    const button = () => screen.getByRole("button", { name: "Save Food › Dairy › Milk" });
    await userEvent.selectOptions(milk, "No");
    await userEvent.click(button());
    await userEvent.selectOptions(milk, "Yes");
    expect(button()).toBeDisabled();
    await userEvent.click(button());
    expect(patches()).toEqual([{ track_expiry: false }]);
    answers[0]();
    await waitFor(() => expect(button()).toBeEnabled());
    expect(milk).toHaveValue("yes");
    await userEvent.click(button());
    await waitFor(() => expect(patches()).toEqual([{ track_expiry: false }, { track_expiry: true }]));
  });
});
