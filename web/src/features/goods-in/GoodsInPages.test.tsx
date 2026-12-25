import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import type { components } from "../../api/schema";
import { initI18n } from "../../i18n";
import { forgetCodes } from "../../lib/knownCodes";
import { renderAt } from "../products/testUtils";
import { order } from "../purchasing/testData";
import { supplier } from "../suppliers/testData";
import { GoodsInListPage } from "./GoodsInListPage";
import { goodsInKeys, supplierReturnKeys } from "./keys";
import { StartReceiptPage } from "./StartReceiptPage";
import { SupplierReturnListPage } from "./SupplierReturnListPage";
import { SupplierReturnPage } from "./SupplierReturnPage";
import { receipt } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

type Return = components["schemas"]["SupplierReturnMadeOut"];
const made = (over: Partial<Return> = {}): Return => ({
  id: "s1", number: "SR-000001", supplier_id: "v1", supplier_code: "ACME", supplier_name: "Acme Foods", status: "posted",
  credit_note_number: "CN-9", expected_credit_minor: 700, posted_by_id: "u1", posted_by_name: "Mona", posted_at: "2026-12-25T09:00:00Z",
  voided_at: null, line_count: 1, notes: null, voided_by_id: null, voided_by_name: null, void_reason: null, replayed_at: null,
  lines: [{ id: "x1", product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", quantity: 3, reason: "Leaking", batch_id: "b1", lot_code: "L1", expiry_date: "2027-01-05", unit_cost_micro: 50_000_000, counted_since: null }],
  ...over,
});
const row = (o = order({ status: "sent" })) => ({ ...o, line_count: 2 });
const routes = (
  <>
    <Route path="/goods-in" element={<GoodsInListPage />} />
    <Route path="/goods-in/new" element={<StartReceiptPage />} />
    <Route path="/goods-in/:id" element={<p>Receiving</p>} />
    <Route path="/supplier-returns" element={<SupplierReturnListPage />} />
    <Route path="/supplier-returns/new" element={<SupplierReturnPage />} />
    <Route path="/supplier-returns/:id" element={<SupplierReturnPage />} />
  </>
);
const CLERK = ["goods_in.receive", "catalogue.view"];
const MANAGER = [...CLERK, "goods_in.no_order", "supplier_returns.manage", "costs.view"];
let drafts = [receipt()].slice(1);
type Extra = (path: string, init: ApiInit) => unknown;
function backend(extra: Extra = () => undefined) {
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    const page = (items: unknown[]) => ({ items, next_cursor: null }) as never;
    if (path.startsWith("/api/goods-in?")) return page(drafts);
    if (path.includes("purchase-orders?") && path.includes("status=sent")) return page([row()]);
    if (path.includes("purchase-orders?")) return page([]);
    if (path.startsWith("/api/suppliers?")) return page([supplier(), supplier({ id: "v2", name: "Old Co", active: false })]);
    if (path === "/api/stock/scan") return { product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", track_expiry: true, quantity: 1, source: "barcode" } as never;
    if (path === "/api/supplier-returns/batches/p1") return [{ id: "b1", lot_code: "L1", expiry_date: "2027-01-05", quantity_remaining: 4 }] as never;
    if (path.startsWith("/api/supplier-returns?")) return page([made(), made({ id: "s2", number: "SR-000002", status: "voided" })]);
    if (path === "/api/supplier-returns/s1") return made() as never;
    throw new Error(`unexpected ${init.method ?? "GET"} ${path}`);
  });
}
const calls = (method: string, end: string) => mocked.mock.calls.filter(([p, i]) => i?.method === method && p.endsWith(end)).map(([p, i]) => ({ path: p, body: i!.json as Record<string, unknown> }));
const button = (name: string | RegExp) => screen.getByRole("button", { name });

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  drafts = [];
  backend();
});
afterEach(() => {
  goodsInKeys.clear();
  supplierReturnKeys.clear();
  forgetCodes();
});

describe("the list of deliveries", () => {
  it("offers a colleague's draft to go on with, and says who started and last edited it", async () => {
    drafts = [receipt(), receipt({ id: "r2", number: "GR-000004", status: "posted" })];
    renderAt("/goods-in", routes, CLERK);
    const draft = (await screen.findByRole("link", { name: "Continue: Acme Foods, PO-000001" })).closest("tr")!;
    expect(draft).toHaveTextContent(/Being received.*Omar.*Layla/);
    expect(screen.getByRole("row", { name: /GR-000004/ })).toHaveTextContent("Finished");
  });
});

describe("starting a delivery", () => {
  it("starts one for an order, once, however often it is tried", async () => {
    let tries = 0;
    backend((path, init) => {
      if (init.method !== "PUT") return undefined;
      if (tries++ === 0) throw new ApiError(0, "network_error", "x");
      return receipt({ id: path.split("/").at(-1) });
    });
    renderAt("/goods-in/new", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "Receive PO-000001" }));
    expect(await screen.findByText(/will not be started twice/)).toBeInTheDocument();
    await userEvent.click(button("Receive PO-000001"));
    expect(await screen.findByText("Receiving")).toBeInTheDocument();
    const puts = calls("PUT", "");
    expect(puts).toHaveLength(2);
    expect(puts[0]).toEqual(puts[1]);
    expect(puts[0].body).toEqual({ supplier_id: "v1", order_id: "o1" });
  });

  it("says who is receiving the order already, and asks before a second delivery", async () => {
    drafts = [receipt()];
    renderAt("/goods-in/new", routes, CLERK);
    expect(await screen.findByText("Omar already started receiving this order")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Receive PO-000001" })).toBeNull();
    expect(screen.getByRole("link", { name: "Continue: PO-000001" })).toHaveAttribute("href", "/goods-in/r1");
    await userEvent.click(button("Start another delivery"));
    expect(screen.getByRole("dialog")).toHaveTextContent("only if a second truck came");
    expect(calls("PUT", "")).toEqual([]);
  });

  it("keeps to the delivery it is unsure about until that is answered", async () => {
    backend((path, init) => {
      if (init.method === "PUT") throw new ApiError(0, "network_error", "x");
      return path.includes("status=sent") ? { items: [row(), row(order({ id: "o2", number: "PO-000002", status: "sent" }))], next_cursor: null } : undefined;
    });
    renderAt("/goods-in/new", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Receive PO-000001" }));
    await screen.findByText(/will not be started twice/);
    expect(button("Receive PO-000001")).toBeEnabled();
    expect(button("Receive PO-000002")).toBeDisabled();
    expect(screen.getByLabelText("Supplier")).toBeDisabled();
    expect(mocked.mock.calls.find(([, i]) => i?.method === "PUT")![1]!.signal).toBeDefined();
  });

  it("offers goods without an order only with the permission, and only from active suppliers", async () => {
    const { unmount } = renderAt("/goods-in/new", routes, CLERK);
    await screen.findByRole("button", { name: "Receive PO-000001" });
    expect(screen.queryByRole("heading", { name: "Goods without an order" })).toBeNull();
    unmount();
    backend((_, init) => (init.method === "PUT" ? receipt({ order_id: null }) : undefined));
    renderAt("/goods-in/new", routes, MANAGER);
    await screen.findByRole("option", { name: "Acme Foods" });
    expect(screen.queryByRole("option", { name: "Old Co" })).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Supplier"), "Acme Foods");
    await userEvent.click(button("Receive without an order"));
    await screen.findByText("Receiving");
    expect(calls("PUT", "")[0].body).toEqual({ supplier_id: "v1", order_id: null });
  });
});

describe("returns to suppliers", () => {
  async function fill() {
    renderAt("/supplier-returns/new", routes, MANAGER);
    await userEvent.selectOptions(await screen.findByLabelText("Supplier"), await screen.findByRole("option", { name: "Acme Foods" }));
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "6001{Enter}");
    expect(await screen.findByLabelText("Pieces: Milk")).toHaveValue("1");
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "6001{Enter}");
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "6001{Enter}");
    await waitFor(() => expect(screen.getByLabelText("Pieces: Milk")).toHaveValue("3"));
    await userEvent.type(screen.getByLabelText("Reason: Milk"), "Leaking");
    await userEvent.selectOptions(await screen.findByLabelText("Use by: Milk"), await screen.findByRole("option", { name: /L1 · 4 pieces left/ }));
  }
  const send = async () => {
    await userEvent.click(button("Return to the supplier"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Return to the supplier" }));
  };
  const posts = () => calls("POST", "/api/supplier-returns");

  it("asks beyond the recorded stock, and records once after a lost answer", async () => {
    let step = 0;
    backend((path, init) => {
      if (path !== "/api/supplier-returns" || init.method !== "POST") return undefined;
      step += 1;
      if (step === 1) throw new ApiError(409, "supplier_return_over_stock", "x", { products: [{ product_id: "p1", balance: 2, quantity: 3 }] });
      if (step === 2) throw new ApiError(0, "network_error", "x");
      return made({ replayed_at: "2026-12-25T09:00:00Z" });
    });
    await fill();
    await send();
    const over = await screen.findByRole("dialog", { name: "More than the recorded stock" });
    expect(over).toHaveTextContent("Milk: 2 pieces in stock, 3 pieces going back");
    await userEvent.click(within(over).getByRole("button", { name: "Return it all the same" }));
    expect(await screen.findByText(/it is not recorded twice/)).toBeInTheDocument();
    await userEvent.click(button("Send the same return again"));
    expect(await screen.findByText(/Already recorded at/)).toBeInTheDocument();
    expect(posts()).toHaveLength(3); // confirmed already: not asked again, and under the same key
    const [first, second, third] = posts().map((p) => p.body);
    expect(first).toMatchObject({ supplier_id: "v1", lines: [{ product_id: "p1", quantity: 3, reason: "Leaking", batch_id: "b1" }] });
    expect(second).toMatchObject({ allow_negative: true });
    expect(third).toEqual(second);
  });

  it("asks before leaving while a scan is looked up, and does not send the return without it", async () => {
    let answer!: (value: unknown) => void;
    let hold = false;
    backend((path) => (path === "/api/stock/scan" && hold ? new Promise((r) => (answer = r)) : undefined));
    await fill();
    hold = true;
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "7001{Enter}");
    await userEvent.click(button("Return to the supplier"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("alert")).toHaveTextContent("1 scan is still being looked up.");
    await userEvent.click(screen.getByRole("link", { name: "Back to the list" }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("1 scan is still being looked up.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Stay on this page" }));
    answer({ product_id: "p2", sku: "RICE1", name: { en: "Rice" }, unit_type: "each", track_expiry: false, quantity: 1, source: "barcode" });
    expect(await screen.findByLabelText("Pieces: Rice")).toHaveValue("1");
  });

  it("names what was scanned while the return was being recorded", async () => {
    let done!: (value: unknown) => void;
    backend((path, init) => (path === "/api/supplier-returns" && init.method === "POST" ? new Promise((r) => (done = r)) : undefined));
    await fill();
    await send();
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "6001{Enter}");
    await screen.findByText("Milk is waiting. The return is being recorded.");
    done(made());
    expect(await screen.findByRole("heading", { name: /SR-000001/ })).toBeInTheDocument();
    expect(screen.getByText(/Not in this return.*Scanned and waiting: Milk\./)).toBeInTheDocument();
  });

  it("is frozen after an unknown outcome: the retry sends the same, and scans wait", async () => {
    let tries = 0;
    backend((path, init) => {
      if (path !== "/api/supplier-returns" || init.method !== "POST") return undefined;
      if (tries++ < 2) throw new ApiError(tries === 1 ? 0 : 504, "network_error", "x");
      return made();
    });
    await fill();
    await send();
    expect(await screen.findByText(/it is not recorded twice/)).toBeInTheDocument();
    expect(screen.queryByText(/Nothing was recorded/)).toBeNull();
    for (const label of ["Supplier", "Pieces: Milk", "Reason: Milk", "Use by: Milk", "Notes", "Credit expected"]) expect(screen.getByLabelText(label)).toBeDisabled();
    expect(button("Remove Milk")).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "6001{Enter}");
    expect(await screen.findByText("Milk is waiting. First send this return again, to find out whether it was recorded.")).toBeInTheDocument();
    await userEvent.click(button("Send the same return again"));
    await waitFor(() => expect(posts()).toHaveLength(2));
    await userEvent.click(await screen.findByRole("button", { name: "Send the same return again" }));
    expect(await screen.findByRole("heading", { name: /SR-000001/ })).toBeInTheDocument();
    expect(screen.getByText(/Not in this return.*Milk/)).toBeInTheDocument();
    const [first, second, third] = posts().map((p) => p.body);
    expect([second, third]).toEqual([first, first]);
  });

  it("can be changed again once the retry was refused", async () => {
    let tries = 0;
    backend((path, init) => {
      if (path !== "/api/supplier-returns" || init.method !== "POST") return undefined;
      if (tries++ === 0) throw new ApiError(0, "network_error", "x");
      throw new ApiError(409, "batch_short", "x", { batch_id: "b1", remaining: 2 });
    });
    await fill();
    await send();
    await userEvent.click(await screen.findByRole("button", { name: "Send the same return again" }));
    expect(await screen.findByText("Only 2 pieces left with this date")).toBeInTheDocument();
    expect(screen.getByLabelText("Pieces: Milk")).toBeEnabled();
  });

  it("asks about a quantity that can hardly be right", async () => {
    await fill();
    await userEvent.clear(screen.getByLabelText("Pieces: Milk"));
    await userEvent.type(screen.getByLabelText("Pieces: Milk"), "16432");
    await userEvent.click(button("Return to the supplier"));
    const question = await screen.findByRole("dialog", { name: "Is 16,432 pieces right?" });
    await userEvent.click(within(question).getByRole("button", { name: "Yes" }));
    expect(await screen.findByRole("dialog", { name: "Return to the supplier" })).toBeInTheDocument();
  });

  it("checks what was found from memory before it is sent", async () => {
    let gone = false;
    let now: object = {};
    backend((path) => {
      if (path !== "/api/stock/scan") return undefined;
      if (gone) throw new ApiError(0, "network_error", "x");
      return { product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", track_expiry: true, quantity: 1, source: "barcode", ...now };
    });
    renderAt("/supplier-returns/new", routes, MANAGER);
    await userEvent.selectOptions(await screen.findByLabelText("Supplier"), await screen.findByRole("option", { name: "Acme Foods" }));
    const box = screen.getByLabelText("Scan a barcode");
    await userEvent.type(box, "6001{Enter}");
    await userEvent.click(await screen.findByRole("button", { name: "Remove Milk" }));
    gone = true;
    await userEvent.type(box, "6001{Enter}");
    const row = (await screen.findByLabelText("Pieces: Milk")).closest("tr")!;
    expect(row).toHaveTextContent("From memory: no connection");
    await userEvent.type(screen.getByLabelText("Reason: Milk"), "Leaking");
    gone = false;
    now = { product_id: "p9", name: { en: "Cream" } };
    await userEvent.click(button("Return to the supplier"));
    await waitFor(() => expect(row).toHaveTextContent("now means Cream"));
    expect(screen.queryByRole("dialog")).toBeNull();
    now = {};
    await userEvent.click(button("Return to the supplier"));
    expect(await screen.findByRole("dialog", { name: "Return to the supplier" })).toBeInTheDocument();
  });

  it("a scan waits while the codes are being checked", async () => {
    let scans = 0;
    let answer = (_: unknown) => {};
    const milk = { product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", track_expiry: true, quantity: 1, source: "barcode" };
    backend((path) => {
      if (path !== "/api/stock/scan") return undefined;
      scans += 1;
      if (scans === 2) throw new ApiError(0, "network_error", "x");
      if (scans === 3) return new Promise((r) => (answer = r));
      return scans === 4 ? { ...milk, product_id: "p7", sku: "CRM", name: { en: "Cream" } } : milk;
    });
    renderAt("/supplier-returns/new", routes, MANAGER);
    await userEvent.selectOptions(await screen.findByLabelText("Supplier"), await screen.findByRole("option", { name: "Acme Foods" }));
    const box = screen.getByLabelText("Scan a barcode");
    await userEvent.type(box, "6001{Enter}");
    await userEvent.click(await screen.findByRole("button", { name: "Remove Milk" }));
    await userEvent.type(box, "6001{Enter}");
    await userEvent.type(await screen.findByLabelText("Reason: Milk"), "Leaking");
    await userEvent.click(button("Return to the supplier"));
    await screen.findByText("Checking the codes…");
    await userEvent.type(box, "7001{Enter}");
    expect(await screen.findByText("Cream is waiting. The codes are being checked.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Pieces: Cream")).toBeNull();
    answer(milk);
    await screen.findByRole("dialog", { name: "Return to the supplier" });
    await userEvent.click(button("Back"));
    expect(await screen.findByLabelText("Pieces: Cream")).toBeInTheDocument();
  });

  it("taking it back has a time limit, and keeps its reason until it is answered", async () => {
    let tries = 0;
    backend((path) => {
      if (!path.endsWith("/void")) return undefined;
      if (tries++ === 0) throw new ApiError(0, "network_error", "x");
      return made({ status: "voided", voided_at: "2026-12-25T10:00:00Z", void_reason: "Not collected" });
    });
    renderAt("/supplier-returns/s1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Take the return back" }));
    const dialog = screen.getByRole("dialog");
    const again = () => userEvent.click(within(dialog).getByRole("button", { name: "Take the return back" }));
    await userEvent.type(within(dialog).getByLabelText("Why did they not leave?"), "Not collected");
    await again();
    await within(dialog).findByText(/nothing is recorded twice/);
    expect(within(dialog).getByLabelText("Why did they not leave?")).toBeDisabled();
    await again();
    await screen.findByText("Taken back");
    const sent = mocked.mock.calls.filter(([p]) => p.endsWith("/void")).map(([, i]) => i!);
    expect(sent.map((i) => i.json)).toEqual([{ reason: "Not collected" }, { reason: "Not collected" }]);
    expect(sent[0].signal).toBeDefined();
  });

  it("says how much a batch still holds", async () => {
    backend((path, init) => {
      if (path !== "/api/supplier-returns" || init.method !== "POST") return undefined;
      throw new ApiError(409, "batch_short", "x", { batch_id: "b1", remaining: 2 });
    });
    await fill();
    await send();
    expect(await screen.findByText("Only 2 pieces left with this date")).toBeInTheDocument();
  });

  it("needs a supplier, a product, a quantity and a reason", async () => {
    renderAt("/supplier-returns/new", routes, MANAGER);
    await screen.findByRole("option", { name: "Acme Foods" });
    await userEvent.click(button("Return to the supplier"));
    expect(screen.getByText("Choose a supplier", { selector: ".field__error" })).toBeInTheDocument();
    expect(screen.getByText("Add a product first")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Scan a barcode"), "6001{Enter}");
    await screen.findByLabelText("Pieces: Milk");
    await userEvent.click(button("Return to the supplier"));
    expect(screen.getByText("Say why it goes back")).toBeInTheDocument();
    expect(posts()).toEqual([]);
  });

  it("is taken back only with a reason, and says when a count had the stock already", async () => {
    backend((path, init) =>
      path.endsWith("/void") && init.method === "POST"
        ? made({ status: "voided", voided_at: "2026-12-25T10:00:00Z", voided_by_name: "Mona", void_reason: "Not collected", lines: [{ ...made().lines[0], counted_since: { number: "SC-000003" } }] })
        : undefined);
    renderAt("/supplier-returns/s1", routes, MANAGER);
    expect(await screen.findByRole("row", { name: /Milk/ })).toHaveTextContent(/3 pieces.*Leaking.*L1.*\$0\.50/);
    await userEvent.click(button("Take the return back"));
    const dialog = screen.getByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Take the return back" }));
    expect(within(dialog).getByText("A reason is required")).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText("Why did they not leave?"), "Not collected");
    await userEvent.click(within(dialog).getByRole("button", { name: "Take the return back" }));
    expect(await screen.findByText("Stock unchanged: counted since in SC-000003")).toBeInTheDocument();
    expect(calls("POST", "/void")).toMatchObject([{ body: { reason: "Not collected" } }]);
    expect(screen.queryByRole("button", { name: "Take the return back" })).toBeNull();
  });

  it("lists them with their state in words", async () => {
    renderAt("/supplier-returns", routes, MANAGER);
    expect(await screen.findByRole("row", { name: /SR-000001/ })).toHaveTextContent("Returned");
    expect(screen.getByRole("row", { name: /SR-000002/ })).toHaveTextContent("Taken back");
  });
});
