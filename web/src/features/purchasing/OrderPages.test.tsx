import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Link, Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { leaveSafely } from "../../components/LeaveGuard";
import { initI18n } from "../../i18n";
import { product, renderAt } from "../products/testUtils";
import { offer, supplier } from "../suppliers/testData";
import { orderKeys } from "./orderKeys";
import { OrderListPage } from "./OrderListPage";
import { OrderPage } from "./OrderPage";
import { order, orderLine, rice } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const MANAGER = ["purchase_orders.manage", "costs.view", "catalogue.view"];
const BUYER = ["purchase_orders.manage", "catalogue.view"];
const LATER = "2026-12-20T09:00:00Z";
const TEXT = "Main Store\nPurchase order PO-000001\n\nAC-1 – Milk – 3 × 12\n";
const routes = (
  <>
    <Route path="/orders" element={<OrderListPage />} />
    <Route path="/orders/new" element={<><Link to="/elsewhere">Away</Link><OrderPage /></>} />
    <Route path="/orders/:id" element={<><Link to="/elsewhere">Away</Link><OrderPage /></>} />
    <Route path="/elsewhere" element={<p>Elsewhere</p>} />
  </>
);

let stored = order();
type Extra = (path: string, init: ApiInit) => unknown;
function backend(extra: Extra = () => undefined) {
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    if (path === "/api/purchase-orders/o1") return stored as never;
    if (path === "/api/purchase-orders/o1/text") return { text: TEXT } as never;
    if (path.startsWith("/api/suppliers?")) return { items: [supplier(), supplier({ id: "v2", code: "OLD", name: "Old Co", active: false })], next_cursor: null } as never;
    if (path === "/api/suppliers/v1/products/search") return [offer({ product_id: "p3", sku: "TEA1", name: { en: "Tea" }, pack_size: 6 })] as never;
    if (path === "/api/products/search") return { items: [product({ id: "p3", sku: "TEA1", name: { en: "Tea" } }), product({ id: "p4", sku: "CUP1", name: { en: "Tea cup" } })], next_cursor: null } as never;
    throw new Error(`unexpected ${path}`);
  });
}
const sent = (method: string, end = "") =>
  mocked.mock.calls.filter(([p, i]) => i?.method === method && p.endsWith(end) && !p.endsWith("/search")).map(([p, i]) => [p, i!.json] as [string, Record<string, unknown>]);
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const packs = (name = "Milk") => screen.findByLabelText(`Packs: ${name}`);
async function type(label: string, text: string) {
  const field = await screen.findByLabelText(label);
  await userEvent.clear(field);
  if (text) await userEvent.type(field, text);
}

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  stored = order();
  backend();
});
afterEach(() => {
  orderKeys.clear();
  vi.restoreAllMocks();
});

describe("the list", () => {
  const row = { ...order(), line_count: 2 };
  it("filters by status and supplier, says the status in words, and loads more", async () => {
    backend((path) => {
      if (!path.startsWith("/api/purchase-orders?")) return undefined;
      return path.includes("cursor=c2")
        ? { items: [{ ...row, id: "o2", number: "PO-000002", status: "received", closed_short: true, total_cost_minor: null }], next_cursor: null }
        : { items: [row], next_cursor: "c2" };
    });
    renderAt("/orders", routes, MANAGER);
    expect(await screen.findByRole("link", { name: "PO-000001" })).toHaveAttribute("href", "/orders/o1");
    expect(screen.getByRole("row", { name: /PO-000001/ })).toHaveTextContent("$38.00");
    expect(within(screen.getByRole("row", { name: /PO-000001/ })).getByText("Draft")).toBeInTheDocument();
    await userEvent.click(button("Load more"));
    const second = await screen.findByRole("row", { name: /PO-000002/ });
    expect(second).toHaveTextContent("Closed, not all received");
    expect(second).toHaveTextContent("cost missing");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "Sent");
    await userEvent.selectOptions(screen.getByLabelText("Supplier"), "Acme Foods");
    await waitFor(() => expect(mocked).toHaveBeenCalledWith("/api/purchase-orders?limit=50&status=sent&supplier_id=v1"));
  });

  it("shows a clerk who receives goods neither costs nor a button to order", async () => {
    backend((path) => (path.startsWith("/api/purchase-orders?") ? { items: [{ ...row, total_cost_minor: null }], next_cursor: null } : undefined));
    renderAt("/orders", routes, ["goods_in.receive"]);
    await screen.findByRole("link", { name: "PO-000001" });
    expect(document.body).not.toHaveTextContent(/cost|total/i);
    expect(screen.queryByRole("link", { name: "New order" })).toBeNull();
  });
});

describe("editing a draft", () => {
  it("saves what the form says, on top of the version it was read as", async () => {
    backend((_, init) => (init.method === "PUT" ? order({ updated_at: LATER, lines: [orderLine({ packs: 5, quantity: 60 }), rice()] }) : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    expect(await packs()).toHaveAttribute("inputmode", "numeric");
    expect(button("Save draft")).toBeDisabled();
    expect(screen.getByText(/Order total/)).toHaveTextContent("$38.00");
    await type("Packs: Milk", "5");
    expect(screen.getByText("= 60 pieces")).toBeInTheDocument();
    expect(screen.getByText(/Order total/)).toHaveTextContent("$50.00");
    await userEvent.click(button("Save draft"));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(sent("PUT")).toEqual([["/api/purchase-orders/o1", {
      supplier_id: "v1", expected_date: "2026-12-28", notes: null, expected_updated_at: "2026-12-20T08:00:00Z",
      lines: [{ product_id: "p1", packs: 5, pack_size: 12, pack_cost_minor: 600 }, { product_id: "p2", packs: 2, pack_size: 5000, pack_cost_minor: 1000 }],
    }]]);
    expect(await packs()).toHaveValue("5");
  });

  it("says a cost is missing, never the sum of the others", async () => {
    renderAt("/orders/o1", routes, MANAGER);
    await type("Pack cost: Rice", "");
    expect(screen.getByText(/Order total/)).toHaveTextContent("cost missing");
    expect(screen.getByText(/Order total/)).not.toHaveTextContent("$");
  });

  it("marks a wrong number, puts the focus there and sends nothing", async () => {
    renderAt("/orders/o1", routes, MANAGER);
    await type("Packs: Milk", "0");
    await userEvent.click(button("Save draft"));
    expect(await screen.findByText("A whole number from 1 to 100,000")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("Packs: Milk")).toHaveFocus());
    expect(sent("PUT")).toEqual([]);
  });

  it("without costs.view shows no cost, sends none and leaves listed pack sizes alone", async () => {
    stored = order({ total_cost_minor: null, lines: [orderLine({ pack_cost_minor: null })] });
    backend((_, init) => (init.method === "PUT" ? order({ updated_at: LATER, total_cost_minor: null }) : undefined));
    renderAt("/orders/o1", routes, BUYER);
    await type("Packs: Milk", "4");
    expect(document.body).not.toHaveTextContent(/cost|total/i);
    expect(screen.queryByLabelText(/Pieces in one pack/)).toBeNull();
    await userEvent.click(button("Save draft"));
    await waitFor(() => expect(sent("PUT")[0][1].lines).toEqual([{ product_id: "p1", packs: 4, pack_size: 12 }]));
  });

  it("keeps what is typed while a save is running, and saves it next", async () => {
    let answer = (_: unknown) => {};
    backend((_, init) => (init.method === "PUT" ? new Promise((done) => (answer = done)) : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    await type("Packs: Milk", "5");
    await userEvent.click(button("Save draft"));
    await type("Packs: Milk", "7");
    expect(button("Save draft")).toBeDisabled();
    await act(async () => answer(order({ updated_at: LATER, lines: [orderLine({ packs: 5, quantity: 60 }), rice()] })));
    expect(await packs()).toHaveValue("7");
    await userEvent.click(button("Save draft"));
    await waitFor(() => expect(sent("PUT")[1][1]).toMatchObject({ expected_updated_at: LATER }));
    expect((sent("PUT")[1][1].lines as { packs: number }[])[0].packs).toBe(7);
  });

  it("removes a product", async () => {
    backend((_, init) => (init.method === "PUT" ? order({ updated_at: LATER, lines: [orderLine()] }) : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Remove Rice" }));
    expect(screen.getByRole("heading", { name: "Products" })).toHaveFocus();
    await userEvent.click(button("Save draft"));
    await waitFor(() => expect(sent("PUT")[0][1].lines).toHaveLength(1));
  });
});

describe("adding products", () => {
  it("offers what the supplier sells first, then the rest", async () => {
    renderAt("/orders/o1", routes, MANAGER);
    await userEvent.type(await screen.findByLabelText("Add a product"), "tea");
    await screen.findByRole("heading", { name: "From Acme Foods" });
    const found = screen.getAllByRole("button", { name: /TEA1|CUP1/ }).map((b) => b.textContent);
    expect(found).toEqual(["Tea · TEA1Pack of 6", "Tea cup · CUP1"]); // Tea is not listed twice
    await userEvent.click(screen.getByRole("button", { name: /CUP1/ }));
    expect(screen.getByText("Tea cup added. Enter its pack size.")).toBeInTheDocument();
    expect(screen.getByLabelText("Add a product")).toHaveFocus();
    expect(screen.getByLabelText("Pieces in one pack: Tea cup")).toHaveValue("");
    expect(screen.getByText("Not on this supplier's list")).toBeInTheDocument();
  });

  it("adds what a scanned barcode means at once, and not twice", async () => {
    backend((path) => (path === "/api/products/search" ? { items: [product({ id: "p3", sku: "TEA1", name: { en: "Tea" } })], next_cursor: null } : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    const box = await screen.findByLabelText("Add a product");
    await userEvent.type(box, "6001234567890{Enter}");
    expect(await packs("Tea")).toHaveValue("1");
    expect(screen.getByLabelText("Pack cost: Tea")).toHaveValue("10.00");
    expect(box).toHaveValue("");
    await userEvent.type(box, "6001234567890{Enter}");
    expect(await screen.findByText("Tea is on the order already")).toBeInTheDocument();
    expect(sent("PUT")).toEqual([]); // Enter in the box does not save the order
    // a scanned card must not end up in an address
    expect(mocked.mock.calls.every(([p]) => !p.includes("6001234567890"))).toBe(true);
  });
});

describe("a draft changed by someone else", () => {
  const theirs = order({ updated_at: LATER, expected_date: null, lines: [orderLine({ packs: 9, quantity: 108 }), rice()] });
  function refuseOnce(code = "order_changed", now = theirs) {
    let tries = 0;
    backend((_, init) => {
      if (init.method === "PUT" && tries++ === 0) {
        stored = now;
        throw new ApiError(409, code, "x");
      }
      if (init.method === "PUT") return order({ updated_at: "2026-12-20T10:00:00Z", lines: [orderLine({ packs: 5, quantity: 60 }), rice()] });
      return undefined;
    });
  }
  async function editAndSave() {
    const view = renderAt("/orders/o1", routes, MANAGER);
    await type("Packs: Milk", "5");
    await userEvent.click(button("Save draft"));
    await screen.findByText(/changed this order while you were editing|no longer a draft/);
    return view;
  }
  const cell = (name: RegExp) => within(screen.getByRole("row", { name })).getAllByRole("cell").map((c) => c.textContent);

  it("shows both versions, and loads the new one only when told to", async () => {
    refuseOnce();
    await editAndSave();
    expect(cell(/Milk/)).toEqual(["Milk", "9 × 12 · $6.00", "5 × 12 · $6.00"]);
    expect(cell(/Expected on/)).toEqual(["Expected on", "—", "Dec 28, 2026"]);
    expect(screen.queryByRole("row", { name: /Rice/ })).toBeNull();
    expect(screen.getByText("Showing the new version drops what you typed.")).toBeInTheDocument();
    await userEvent.click(button("Show the new version"));
    expect(await packs()).toHaveValue("9");
    expect(sent("PUT")).toHaveLength(1);
  });

  it("goes back to what was typed", async () => {
    refuseOnce();
    await editAndSave();
    await userEvent.click(button("Back"));
    expect(await packs()).toHaveValue("5");
  });

  it("saves the user's own over it when told to", async () => {
    refuseOnce();
    await editAndSave();
    await userEvent.click(button("Save mine over it"));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(sent("PUT")[1][1]).toMatchObject({ expected_updated_at: LATER, expected_date: "2026-12-28" });
  });

  it("cannot save over an order that was sent, but still shows both", async () => {
    refuseOnce("order_not_draft", { ...theirs, status: "sent" });
    await editAndSave();
    expect(screen.getByRole("alert")).toHaveTextContent("It is now: Sent");
    expect(screen.queryByRole("button", { name: "Save mine over it" })).toBeNull();
    await userEvent.click(button("Show the new version"));
    await waitFor(() => expect(screen.queryByLabelText("Packs: Milk")).toBeNull());
    expect(screen.getByRole("heading", { name: /PO-000001/ })).toHaveTextContent("Sent");
  });

  it("counts as saved when the stored order is what was sent: an earlier answer got lost", async () => {
    refuseOnce("order_changed", order({ updated_at: LATER, lines: [orderLine({ packs: 5, quantity: 60 }), rice()] }));
    renderAt("/orders/o1", routes, MANAGER);
    await type("Packs: Milk", "5");
    await userEvent.click(button("Save draft"));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });

  it("takes a newer version over by itself only while nothing is typed", async () => {
    const { queryClient } = renderAt("/orders/o1", routes, MANAGER);
    await packs();
    const reread = async (now: typeof stored) => {
      stored = now;
      await act(() => queryClient.invalidateQueries({ queryKey: ["orders", "detail"] }));
    };
    await reread(theirs);
    await waitFor(async () => expect(await packs()).toHaveValue("9"));
    await type("Packs: Milk", "4");
    await reread({ ...theirs, updated_at: "2026-12-20T10:30:00Z", lines: [orderLine({ packs: 8, quantity: 96 })] });
    expect(await screen.findByText(/you can compare the two/)).toBeInTheDocument();
    expect(await packs()).toHaveValue("4");
    await reread({ ...theirs, status: "sent", updated_at: "2026-12-20T11:00:00Z" });
    expect(await screen.findByText(/you can compare the two/)).toBeInTheDocument();
    expect(await packs()).toHaveValue("4");
  });
});

describe("a new order", () => {
  async function fill() {
    const view = renderAt("/orders/new", routes, MANAGER);
    expect(screen.queryByLabelText("Add a product")).toBeNull();
    const choice = screen.getByLabelText("Supplier");
    await userEvent.selectOptions(choice, await within(choice).findByRole("option", { name: "Acme Foods" }));
    expect(within(choice).queryByRole("option", { name: "Old Co" })).toBeNull();
    await userEvent.type(screen.getByLabelText("Add a product"), "tea");
    await userEvent.click(await screen.findByRole("button", { name: /TEA1/ }));
    expect(choice).toBeDisabled();
    return view;
  }
  const made = () => order({ lines: [orderLine({ product_id: "p3", name: { en: "Tea" } })] });

  it("is saved as a draft and opened, without asking whether to leave", async () => {
    backend((path, init) => (init.method === "POST" && path === "/api/purchase-orders" ? { ...made(), replayed_at: null } : undefined));
    await fill();
    await userEvent.click(button("Save draft"));
    expect(await screen.findByRole("heading", { name: /PO-000001/ })).toHaveTextContent("Draft");
    expect(screen.getByText(/The draft is saved. It is not sent yet/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(sent("POST")[0][1]).toEqual({
      supplier_id: "v1", expected_date: null, notes: null, idempotency_key: expect.any(String),
      lines: [{ product_id: "p3", packs: 1, pack_size: 6, pack_cost_minor: 1000 }],
    });
  });

  it("sends the same key after a lost answer, and says it was recorded already", async () => {
    let tries = 0;
    backend((path, init) => {
      if (init.method !== "POST" || path !== "/api/purchase-orders") return undefined;
      if (tries++ === 0) throw new ApiError(502, "http_502", "x");
      return { ...made(), replayed_at: "2026-12-20T08:00:00Z" };
    });
    await fill();
    await userEvent.click(button("Save draft"));
    expect(await screen.findByText(/may have been saved all the same/)).toBeInTheDocument();
    await userEvent.click(button("Save draft"));
    expect(await screen.findByText(/Already recorded at Dec 20, 2026/)).toBeInTheDocument();
    expect(screen.queryByText(/The draft is saved/)).toBeNull();
    const [a, b] = sent("POST");
    expect(a[1]).toEqual(b[1]);
  });
});

describe("leaving with unsaved changes", () => {
  it("asks first, stays or goes", async () => {
    renderAt("/orders/o1", routes, MANAGER);
    await type("Packs: Milk", "5");
    await userEvent.click(screen.getByRole("link", { name: "Away" }));
    const dialog = await screen.findByRole("dialog", { name: "Leave without saving?" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Stay on this page" }));
    expect(await packs()).toHaveValue("5");
    await userEvent.click(screen.getByRole("link", { name: "Away" }));
    await userEvent.click(await screen.findByRole("button", { name: "Leave without saving" }));
    expect(await screen.findByText("Elsewhere")).toBeInTheDocument();
  });

  it("guards the tab and signing out, and only while something is unsaved", async () => {
    const unload = () => {
      const e = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(e);
      return e.defaultPrevented;
    };
    const out = vi.fn();
    renderAt("/orders/o1", routes, MANAGER);
    await packs();
    expect(unload()).toBe(false);
    leaveSafely(out);
    expect(out).toHaveBeenCalledTimes(1);
    await type("Packs: Milk", "5");
    expect(unload()).toBe(true);
    act(() => leaveSafely(out));
    expect(out).toHaveBeenCalledTimes(1);
    await userEvent.click(await screen.findByRole("button", { name: "Leave without saving" }));
    expect(out).toHaveBeenCalledTimes(2);
    await type("Packs: Milk", "3");
    await userEvent.click(screen.getByRole("link", { name: "Away" }));
    expect(await screen.findByText("Elsewhere")).toBeInTheDocument();
  });
});

describe("sending", () => {
  const sentOrder = () => order({ status: "sent", updated_at: LATER, sent_at: LATER });
  const open = async () => {
    renderAt("/orders/o1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Send…" }));
    return screen.getByRole("dialog");
  };

  it("copies exactly the text of the server, and is sent only when the user says so", async () => {
    const user = userEvent.setup();
    backend((path, init) => (init.method === "POST" && path.endsWith("/send") ? (stored = sentOrder()) : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    await user.click(await screen.findByRole("button", { name: "Send…" }));
    expect(screen.queryByRole("button", { name: "Mark as sent" })).toBeNull();
    await waitFor(() => expect(button("Copy as text")).toBeEnabled());
    await user.click(button("Copy as text"));
    await screen.findByText(/^Copied/);
    expect(await navigator.clipboard.readText()).toBe(TEXT);
    expect(sent("POST")).toEqual([]);
    await user.click(button("Mark as sent"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent("POST")).toEqual([["/api/purchase-orders/o1/send", { expected_updated_at: "2026-12-20T08:00:00Z" }]]);
    const title = screen.getByRole("heading", { name: /PO-000001/ });
    expect(title).toHaveTextContent("Sent");
    await waitFor(() => expect(title).toHaveFocus());
    expect(screen.queryByLabelText("Packs: Milk")).toBeNull();
  });

  it("shows the text, selected, when the browser refuses to copy", async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("no"));
    renderAt("/orders/o1", routes, MANAGER);
    await user.click(await screen.findByRole("button", { name: "Send…" }));
    await waitFor(() => expect(button("Copy as text")).toBeEnabled());
    await user.click(button("Copy as text"));
    const box = (await screen.findByLabelText(/does not allow copying/)) as HTMLTextAreaElement;
    expect(box.value).toBe(TEXT);
    expect(box).toHaveFocus();
    expect([box.selectionStart, box.selectionEnd]).toEqual([0, TEXT.length]);
    expect(button("Mark as sent")).toBeEnabled();
  });

  it("prints with costs only when ticked, and does not take printing for sending", async () => {
    const sheets: string[] = [];
    vi.spyOn(window, "print").mockImplementation(() => {
      sheets.push(document.getElementById("order-print-root")!.textContent!);
      window.dispatchEvent(new Event("afterprint"));
    });
    const dialog = await open();
    await userEvent.click(within(dialog).getByRole("button", { name: "Print or save as PDF" }));
    await userEvent.click(within(dialog).getByLabelText("Show costs on the printed order"));
    await userEvent.click(within(dialog).getByRole("button", { name: "Print or save as PDF" }));
    expect(sheets[0]).not.toContain("$");
    expect(sheets[1]).toContain("$38.00");
    expect(sent("POST")).toEqual([]);
    expect(button("Mark as sent")).toBeEnabled();
  });

  it("offers no costs on the sheet without costs.view", async () => {
    renderAt("/orders/o1", routes, BUYER);
    await userEvent.click(await screen.findByRole("button", { name: "Send…" }));
    expect(within(screen.getByRole("dialog")).queryByRole("checkbox")).toBeNull();
  });

  it("saves an edited draft first", async () => {
    backend((_, init) => (init.method === "PUT" ? order({ updated_at: LATER, lines: [orderLine({ packs: 5, quantity: 60 }), rice()] }) : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    await type("Packs: Milk", "5");
    await userEvent.click(button("Save and send"));
    expect(await screen.findByRole("dialog", { name: "Send the order" })).toBeInTheDocument();
    expect(sent("PUT")).toHaveLength(1);
  });

  it("does not mark a version nobody saw: it shows the order as it is now", async () => {
    vi.spyOn(window, "print").mockImplementation(() => {});
    backend((path) => {
      if (!path.endsWith("/send")) return undefined;
      stored = order({ updated_at: LATER, lines: [orderLine({ packs: 9, quantity: 108 })] });
      throw new ApiError(409, "order_changed", "x");
    });
    const dialog = await open();
    await userEvent.click(within(dialog).getByRole("button", { name: "Print or save as PDF" }));
    await userEvent.click(button("Mark as sent"));
    expect(await screen.findByText(/changed before it was marked as sent/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await packs()).toHaveValue("9");
  });
});

describe("an order that was sent", () => {
  it("shows ordered and received, and closes one that is not coming in full", async () => {
    stored = order({ status: "partly_received", sent_at: LATER, lines: [orderLine({ quantity_received: 24 }), rice({ quantity_received: 10_000 })] });
    backend((path) => (path.endsWith("/close-short") ? (stored = { ...stored, status: "received", closed_short: true }) : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    const row = await screen.findByRole("row", { name: /Milk/ });
    expect(row).toHaveTextContent("36 pieces");
    expect(row).toHaveTextContent("24 pieces12 pieces still to come");
    expect(screen.queryByRole("button", { name: "Cancel order" })).toBeNull();
    await userEvent.click(button("Close the order"));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Close the order" }));
    expect(await screen.findByText("Closed, not all received")).toBeInTheDocument();
    expect(screen.getByText("12 pieces did not come")).toBeInTheDocument();
  });

  it("is copied under a key, and the copy says what was left out", async () => {
    stored = order({ status: "sent", sent_at: LATER });
    const copy = order({ id: "o2", number: "PO-000002", left_out: [{ product_id: "p2", sku: "RICE1", name: { en: "Rice" } }] });
    let tries = 0;
    backend((path) => {
      if (path === "/api/purchase-orders/o2") return copy;
      if (!path.endsWith("/copy")) return undefined;
      if (tries++ === 0) throw new ApiError(0, "network_error", "x");
      return { ...copy, replayed_at: LATER };
    });
    renderAt("/orders/o1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Copy to a new order" }));
    await screen.findByRole("alert");
    await userEvent.click(button("Copy to a new order"));
    expect(await screen.findByRole("heading", { name: /PO-000002/ })).toBeInTheDocument();
    expect(screen.getByText(/Already recorded at/)).toBeInTheDocument();
    expect(screen.getByText(/Not copied, because they are discontinued/)).toHaveTextContent("Rice · RICE1");
    const [a, b] = sent("POST", "/copy");
    expect(a).toEqual(b);
  });

  it("gives a clerk who receives goods the lines without costs, and no buttons", async () => {
    for (const status of ["draft", "sent"] as const) {
      stored = order({ status, total_cost_minor: null, lines: [orderLine({ pack_cost_minor: null })] });
      const { unmount } = renderAt("/orders/o1", routes, ["goods_in.receive"]);
      expect(await screen.findByRole("row", { name: /Milk/ })).toHaveTextContent("3 × 12 pieces");
      expect(document.body).not.toHaveTextContent(/cost|total/i);
      expect(screen.queryByRole("button")).toBeNull();
      unmount();
    }
  });

  it("cancels only after asking", async () => {
    stored = order({ status: "sent", sent_at: LATER });
    backend((path) => (path.endsWith("/cancel") ? (stored = { ...stored, status: "cancelled", cancelled_at: LATER }) : undefined));
    renderAt("/orders/o1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Cancel order" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("tell the supplier too");
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel order" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: /PO-000001/ })).toHaveTextContent("Cancelled"));
  });
});
