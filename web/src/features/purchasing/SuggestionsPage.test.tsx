import { screen, waitFor, within } from "@testing-library/react";
import { onlineManager } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { orderKeys } from "./orderKeys";
import { SuggestionsPage } from "./SuggestionsPage";
import { order, suggestion } from "./testData";
import type { Suggestion } from "./types";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const MANAGER = ["purchase_orders.manage", "costs.view", "catalogue.view"];
const routes = <Route path="/" element={<SuggestionsPage />} />;
const milk = suggestion();
const rice = suggestion({
  product_id: "p2", sku: "RICE1", name: { en: "Rice" }, unit_type: "weight", pack_size: 5000, packs: 2, balance: 2500, on_order: 0, sold: 42_000,
});
const eggs = suggestion({ product_id: "p3", sku: "EGG1", name: { en: "Eggs" }, in_draft: 24, drafts: [{ id: "o7", number: "PO-000007" }] });
const lost = suggestion({ product_id: "p9", sku: "SALT1", name: { en: "Salt" }, supplier_id: null, pack_size: null, packs: null, lead_time_days: null });

let lines: Suggestion[];
let at: string | null;
type Extra = (path: string, init: ApiInit) => unknown;
function backend(extra: Extra = () => undefined) {
  const groups = () => ({
    suggested_at: at,
    suppliers: lines.length ? [{ supplier_id: "v1", code: "ACME", name: "Acme Foods", lead_time_days: 2, products: lines.length }] : [],
    without_supplier: at ? 1 : 0,
  });
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    if (path === "/api/purchase-suggestions" || path.endsWith("/refresh")) return groups() as never;
    if (path.startsWith("/api/purchase-suggestions/products?")) {
      return { items: path.includes("supplier_id=v1") ? lines : [lost], next_cursor: null } as never;
    }
    throw new Error(`unexpected ${path}`);
  });
}
const orders = () => mocked.mock.calls.filter(([p]) => p.endsWith("/v1/order")).map(([, i]) => i!.json as { lines: unknown; idempotency_key: string });
const item = async (name: string) => (await screen.findByRole("checkbox", { name: new RegExp(name) })).closest("li")!;
const made = { ...order({ id: "o9", number: "PO-000009" }), replayed_at: null as string | null };

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  lines = [milk, rice, eggs];
  at = "2026-12-20T05:00:00Z";
  backend();
});
afterEach(() => orderKeys.clear());

describe("SuggestionsPage", () => {
  it("gives the reason in words and what the packs make, by supplier", async () => {
    renderAt("/", routes, MANAGER);
    expect(await screen.findByText("Calculated Dec 20, 2026, 5:00 AM")).toBeInTheDocument();
    expect(await item("Milk")).toHaveTextContent("12 left, 24 on order, sells about 6 a day");
    expect(await item("Milk")).toHaveTextContent("× 12 pieces = 36 pieces");
    expect(await item("Rice")).toHaveTextContent("2.500 kg left, sells about 1.5 kg a day");
    expect(await item("Rice")).toHaveTextContent("× 5.000 kg = 10.000 kg");
    const input = screen.getByLabelText("Packs: Milk");
    expect(input).toHaveAttribute("inputmode", "numeric");
    await userEvent.clear(input);
    await userEvent.type(input, "5");
    expect(await item("Milk")).toHaveTextContent("= 60 pieces");
  });

  it("leaves out by itself what is on a draft already, and links to that draft", async () => {
    renderAt("/", routes, MANAGER);
    const li = await item("Eggs");
    expect(within(li).getByRole("checkbox")).not.toBeChecked();
    expect(li).toHaveTextContent("Already on draft PO-000007");
    expect(within(li).getByRole("link", { name: "PO-000007" })).toHaveAttribute("href", "/orders/o7");
    expect(within(await item("Milk")).getByRole("checkbox")).toBeChecked();
    expect(screen.getByRole("button", { name: "Create order (2 products)" })).toBeEnabled();
  });

  it("orders what is ticked, with the packs typed, and links to the draft", async () => {
    backend((path) => {
      if (!path.endsWith("/order")) return undefined;
      lines = [eggs];
      return made;
    });
    renderAt("/", routes, MANAGER);
    await item("Milk");
    await userEvent.clear(screen.getByLabelText("Packs: Milk"));
    await userEvent.type(screen.getByLabelText("Packs: Milk"), "5");
    await userEvent.click(within(await item("Rice")).getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: "Create order (1 product)" }));
    const link = await screen.findByRole("link", { name: "PO-000009" });
    expect(link).toHaveAttribute("href", "/orders/o9");
    expect(link.closest("p")).toHaveFocus();
    expect(orders()[0].lines).toEqual([{ product_id: "p1", packs: 5 }]);
    await waitFor(() => expect(screen.queryByRole("checkbox", { name: /Milk/ })).toBeNull());
  });

  it("keeps the link when the supplier's last product was ordered", async () => {
    backend((path) => {
      if (!path.endsWith("/order")) return undefined;
      lines = [];
      return made;
    });
    renderAt("/", routes, MANAGER);
    await item("Milk");
    await userEvent.click(screen.getByRole("button", { name: /Create order/ }));
    await waitFor(() => expect(screen.queryByRole("checkbox")).toBeNull());
    expect(screen.getByRole("link", { name: "PO-000009" })).toBeInTheDocument();
  });

  /** Takes the ordered lines off the list, as the server does, also when its answer is lost. */
  function losesAnswer(...answers: (ApiError | object)[]) {
    backend((path, init) => {
      if (!path.endsWith("/order")) return undefined;
      const ordered = new Set((init.json as { lines: { product_id: string }[] }).lines.map((ln) => ln.product_id));
      lines = lines.filter((ln) => !ordered.has(ln.product_id));
      const next = answers.shift()!;
      if (next instanceof ApiError) throw next;
      return next;
    });
  }

  it("keeps the lines after a lost answer, sends them again under the same key, and names the order", async () => {
    lines = [milk, rice]; // nothing else keeps the supplier on the list
    losesAnswer(new ApiError(503, "http_503", "x"), { ...made, replayed_at: "2026-12-20T08:00:00Z" });
    renderAt("/", routes, MANAGER);
    await item("Milk");
    await userEvent.clear(screen.getByLabelText("Packs: Milk"));
    await userEvent.type(screen.getByLabelText("Packs: Milk"), "5");
    await userEvent.click(screen.getByRole("button", { name: /Create order/ }));
    expect(await screen.findByText(/may have been made already/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("checkbox")).toBeNull());
    expect(screen.getByRole("heading", { name: /Acme Foods/ })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(expect.arrayContaining(["Milk: 5 packs", "Rice: 2 packs"]));
    await userEvent.click(screen.getByRole("button", { name: "Send the same order again" }));
    expect(await screen.findByText(/Already recorded at Dec 20, 2026/)).toHaveTextContent("PO-000009");
    expect(orders()[0]).toEqual(orders()[1]);
    expect(screen.queryByRole("button", { name: "Send the same order again" })).toBeNull();
  });

  it("offers no second order of the same lines while the first is unsure", async () => {
    // it was not recorded: the lines are still on the list
    backend((path) => {
      if (path.endsWith("/order")) throw new ApiError(0, "network_error", "x");
    });
    renderAt("/", routes, MANAGER);
    await item("Milk");
    await userEvent.click(screen.getByRole("button", { name: /Create order/ }));
    await screen.findByRole("button", { name: "Send the same order again" });
    expect(screen.queryByRole("button", { name: /Create order/ })).toBeNull();
    expect(screen.queryByRole("checkbox", { name: /Milk/ })).toBeNull();
    expect(screen.getByRole("checkbox", { name: /Eggs/ })).toBeInTheDocument();
  });

  it("goes back to the list when the second try is refused", async () => {
    let tries = 0;
    backend((path) => {
      if (!path.endsWith("/order")) return undefined;
      throw tries++ === 0 ? new ApiError(0, "network_error", "x") : new ApiError(409, "suggestion_outdated", "x", { product_ids: ["p1"] });
    });
    renderAt("/", routes, MANAGER);
    await item("Milk");
    await userEvent.click(screen.getByRole("button", { name: /Create order/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Send the same order again" }));
    expect(await screen.findByText(/^Milk/, { selector: "bdi" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Create order/ })).toBeEnabled();
  });

  it("marks wrong packs and sends nothing; those of an unticked product do not matter", async () => {
    renderAt("/", routes, MANAGER);
    await item("Milk");
    await userEvent.clear(screen.getByLabelText("Packs: Eggs"));
    await userEvent.clear(screen.getByLabelText("Packs: Milk"));
    await userEvent.click(screen.getByRole("button", { name: /Create order/ }));
    expect(await screen.findAllByText("A whole number from 1 to 100,000")).toHaveLength(1);
    expect(screen.getByLabelText("Packs: Milk")).toHaveFocus();
    expect(orders()).toEqual([]);
  });

  it.each([["suggestion_gone", false], ["suggestion_outdated", true]])("names the product behind %s and reads the list again", async (code, refreshes) => {
    backend((path) => {
      if (!path.endsWith("/order")) return undefined;
      lines = [rice];
      throw new ApiError(409, code, "x", { product_ids: ["p1"] });
    });
    renderAt("/", routes, MANAGER);
    await item("Milk");
    await userEvent.click(screen.getByRole("button", { name: /Create order/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/^Milk: /);
    expect(Boolean(within(alert).queryByRole("button", { name: "Refresh" }))).toBe(refreshes);
    await waitFor(() => expect(screen.queryByRole("checkbox", { name: /Milk/ })).toBeNull());
  });

  it("does not order twice by an old tick what came onto a draft meanwhile", async () => {
    const { queryClient } = renderAt("/", routes, MANAGER);
    const box = within(await item("Milk")).getByRole("checkbox");
    await userEvent.click(box);
    await userEvent.click(box);
    expect(box).toBeChecked();
    lines = [{ ...milk, drafts: [{ id: "o8", number: "PO-000008" }] }, rice];
    await queryClient.invalidateQueries({ queryKey: ["suggestions"] });
    await waitFor(async () => expect(within(await item("Milk")).getByRole("checkbox")).not.toBeChecked());
  });

  it("lists products without a supplier apart, with a link to set one, and asks to check a capped line", async () => {
    lines = [{ ...milk, capped: true, packs: 100_000 }];
    renderAt("/", routes, MANAGER);
    expect(await item("Milk")).toHaveTextContent(/Check the packs and the pack size/);
    const apart = screen.getByRole("region", { name: /Products without a supplier/ });
    expect(await within(apart).findByText("Salt")).toBeInTheDocument();
    expect(within(apart).getByRole("link", { name: /Set a supplier/ })).toHaveAttribute("href", "/products/p9");
    expect(within(apart).queryByRole("checkbox")).toBeNull();
  });

  it("says when nothing was calculated yet, and does so on request", async () => {
    at = null;
    lines = [];
    renderAt("/", routes, MANAGER);
    expect(await screen.findByText(/Not calculated yet/)).toBeInTheDocument();
    at = "2026-12-20T09:00:00Z";
    lines = [milk];
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await item("Milk")).toBeInTheDocument();
    expect(screen.getByText(/^Calculated/)).toBeInTheDocument();
  });
});

describe("without a connection", () => {
  afterEach(() => onlineManager.setOnline(true));
  it("neither an order nor a refresh waits in silence, and both have a time limit", async () => {
    backend((_, init) => {
      if (init.method === "POST") throw new ApiError(0, "network_error", "x");
    });
    renderAt("/", routes, MANAGER);
    await item("Milk");
    onlineManager.setOnline(false);
    await userEvent.click(screen.getByRole("button", { name: /^Create order/ }));
    await waitFor(() => expect(orders()).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    const posts = () => mocked.mock.calls.filter(([, i]) => i?.method === "POST");
    await waitFor(() => expect(posts()).toHaveLength(2));
    for (const [path, init] of posts()) expect(init!.signal, path).toBeDefined();
  });
});
