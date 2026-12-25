import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { CREDIT_TENDER, FakeCheckout, GIFT_TENDER, POINTS_TENDER, RECEIPT, TENDERS } from "./checkoutTestUtils";
import { noSaleKeys } from "./drawerKeys";
import { returnKeys } from "./returnKey";
import { FakeBasket } from "./sellTestUtils";
import { FakeServer, renderTill, SHIFT } from "./testUtils";
import { withoutIds } from "../../test/withoutIds";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
let checkout: FakeCheckout;
let print: ReturnType<typeof vi.spyOn>;
beforeEach(() => {
  returnKeys.clear();
  noSaleKeys.clear();
  server = new FakeServer();
  server.attach(mocked);
  server.signedIn = true;
  server.shift = { ...SHIFT };
  server.tenders = TENDERS;
  checkout = new FakeCheckout();
  checkout.attach(server, new FakeBasket());
  print = vi.spyOn(window, "print").mockImplementation(() => {});
});
afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  vi.restoreAllMocks();
});

const key = (k: string) => fireEvent.keyDown(document.activeElement ?? document.body, { key: k });
async function openReturns() {
  await screen.findByRole("textbox", { name: "Scan a barcode" });
  key("F9");
  return screen.findByRole("dialog", { name: "Returns" });
}
async function lookup(dlg: HTMLElement, code = "R0001") {
  await userEvent.type(within(dlg).getByLabelText("Receipt code"), `${code}{Enter}`);
  await within(dlg).findByRole("table", { name: "Sold items" });
}
/** Keeps the first request to `path` waiting until `answer` is called; later ones go on as usual. */
function holdFirst(path: string, seen: (body: Record<string, unknown>) => void) {
  let answer = (_: unknown) => {};
  let arrived = () => {};
  const first = new Promise<void>((r) => (arrived = r));
  let held = false;
  const handle = checkout.handle.bind(checkout);
  checkout.handle = (c) => {
    if (held || c.path !== path) return handle(c);
    held = true;
    seen((c.json ?? {}) as Record<string, unknown>);
    arrived();
    return new Promise((r) => (answer = r));
  };
  return { first, answer: (v: unknown) => answer(v) };
}
const qty = (dlg: HTMLElement, name: string) => within(dlg).getByLabelText(`Quantity to return: ${name}`);

describe("ReturnsScreen", () => {
  it("returns cannot exceed remaining quantity", async () => {
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(within(dlg).getByText("3 left")).toBeInTheDocument();
    await userEvent.type(qty(dlg, "Milk"), "5");
    expect(within(dlg).getByRole("alert")).toHaveTextContent("Only 3 left to return");
    expect(within(dlg).getByRole("button", { name: "Refund" })).toBeDisabled();
    await userEvent.clear(qty(dlg, "Milk"));
    await userEvent.type(qty(dlg, "Milk"), "3");
    expect(within(dlg).queryByRole("alert")).toBeNull();
    expect(within(dlg).getByRole("button", { name: "Refund" })).toBeEnabled();
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(1));
    expect(checkout.returnBodies[0]).toMatchObject({
      sale_id: "sale1", method: "cash", lines: [{ sale_line_id: "sl1", quantity: 3, disposition: "sellable" }],
    });
    expect(checkout.returnBodies[0].idempotency_key).toMatch(/^[0-9a-f-]{36}$/);
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(checkout.receiptCalls).toEqual(["POST /api/returns/ret1/receipt"]);
    expect(await within(dlg).findByTestId("return-refund")).toHaveTextContent("$5.00");
  });

  it("a weighed line is entered in kilograms and sent as grams; waste is a disposition", async () => {
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(within(dlg).getByText("1.500 kg left")).toBeInTheDocument();
    await userEvent.type(qty(dlg, "Apples"), "1.6");
    expect(within(dlg).getByRole("alert")).toHaveTextContent("Only 1.500 kg left");
    await userEvent.clear(qty(dlg, "Apples"));
    await userEvent.type(qty(dlg, "Apples"), "0.75");
    await userEvent.selectOptions(within(dlg).getByLabelText("What happens to: Apples"), "waste");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(1));
    expect(checkout.returnBodies[0].lines).toEqual([{ sale_line_id: "sl2", quantity: 750, disposition: "waste" }]);
  });

  it("an original tender is offered, with its reference, and a card-looking reference is blocked", async () => {
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "1");
    const method = within(dlg).getByLabelText("Refund method");
    expect(within(method).getAllByRole("option").map((o) => o.textContent)).toEqual(["Cash", "Card"]);
    await userEvent.selectOptions(method, "card");
    const ref = within(dlg).getByLabelText("Reference");
    expect(ref).toHaveValue("AUTH-77");
    await userEvent.clear(ref);
    await userEvent.type(ref, "4539148803436467");
    expect(within(dlg).getByRole("alert")).toHaveTextContent("card number");
    expect(within(dlg).getByRole("button", { name: "Refund" })).toBeDisabled();
    await userEvent.clear(ref);
    await userEvent.type(ref, "AUTH-78");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(1));
    expect(checkout.returnBodies[0]).toMatchObject({ method: "card", reference: "AUTH-78" });
    expect(withoutIds(checkout.returnBodies)).not.toContain("4539");
  });

  it("asks a supervisor and keeps the same key for the retry", async () => {
    checkout.returnNeedsApproval = true;
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "boss");
    await userEvent.type(within(approval).getByLabelText("PIN"), "4321");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(2));
    expect(checkout.returnBodies[1].approval).toEqual({ username: "boss", pin: "4321" });
    expect(checkout.returnBodies[1].idempotency_key).toBe(checkout.returnBodies[0].idempotency_key);
  });

  it("an unknown outcome locks the form and a retry sends the same body and key", async () => {
    checkout.returnErrors = [new ApiError(0, "network_error", "x")];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "2");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("did not answer");
    expect(qty(dlg, "Milk")).toBeDisabled();
    await userEvent.click(within(dlg).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(2));
    expect(checkout.returnBodies[1]).toEqual(checkout.returnBodies[0]);
    await within(dlg).findByTestId("return-refund");
  });

  it("Close is blocked while the outcome is unknown", async () => {
    checkout.returnErrors = [new ApiError(0, "network_error", "x")];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "2");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await within(dlg).findByRole("button", { name: "Retry" });
    expect(within(dlg).getByRole("button", { name: "Close" })).toBeDisabled();
    expect(within(dlg).getByRole("status")).toHaveTextContent("Press Retry");
    key("Escape");
    expect(screen.getByRole("dialog", { name: "Returns" })).toBeInTheDocument();
    await userEvent.click(within(dlg).getByRole("button", { name: "Retry" }));
    await within(dlg).findByTestId("return-refund");
  });

  it("a key that paid another refund is given up: the next attempt has a new one", async () => {
    checkout.returnErrors = [new ApiError(0, "network_error", "x"), new ApiError(409, "idempotency_conflict", "x")];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await userEvent.click(await within(dlg).findByRole("button", { name: "Retry" }));
    expect(await within(dlg).findByText(/This refund was not recorded/)).toBeInTheDocument();
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await within(dlg).findByTestId("return-refund");
    const [a, b, c] = checkout.returnBodies.map((body) => body.idempotency_key);
    expect(b).toBe(a);
    expect(c).not.toBe(a);
  });

  it("a remount and the same no-receipt submit reuse the key", async () => {
    checkout.returnErrors = [new ApiError(0, "network_error", "x")];
    const submitNoReceipt = async () => {
      const dlg = await openReturns();
      await userEvent.click(within(dlg).getByRole("button", { name: "No receipt" }));
      await userEvent.type(within(dlg).getByLabelText("Product name, SKU or barcode"), "milk");
      await userEvent.click(await within(dlg).findByRole("button", { name: /Milk/ }));
      await userEvent.type(within(dlg).getByLabelText("Reason"), "no receipt, damaged");
      await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
      return dlg;
    };
    const first = renderTill();
    const dlg = await submitNoReceipt();
    await within(dlg).findByRole("button", { name: "Retry" });
    first.unmount(); // the till screen is torn down with the unknown refund still open
    renderTill();
    await submitNoReceipt();
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(2));
    expect(checkout.returnBodies[1].idempotency_key).toBe(checkout.returnBodies[0].idempotency_key);
    expect(checkout.returnBodies[1]).toEqual(checkout.returnBodies[0]);
  });

  it("in a later shift an unanswered refund meets its old key and is told; entered again it is a new one", async () => {
    checkout.returnErrors = [new ApiError(500, "internal_error", "x")]; // no answer either
    const refund = async () => {
      const dlg = await openReturns();
      await lookup(dlg);
      await userEvent.type(qty(dlg, "Milk"), "1");
      await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
      return dlg;
    };
    const first = renderTill();
    await within(await refund()).findByRole("button", { name: "Retry" });
    first.unmount();
    server.shift = { ...SHIFT, id: "sh2" };
    const handle = checkout.handle.bind(checkout);
    checkout.handle = async (c) => {
      const answer = await handle(c);
      return c.path === "/api/returns" ? { ...(answer as object), replayed_at: "2026-12-21T09:30:00Z" } : answer;
    };
    renderTill();
    const dlg = await refund();
    expect(await within(dlg).findByText(/Already recorded at .*; nothing new was recorded\. If this is a different one, enter it again\./)).toBeInTheDocument();
    await userEvent.click(within(dlg).getByRole("button", { name: "Done" }));
    await refund();
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(3));
    const [a, b, c] = checkout.returnBodies.map((body) => body.idempotency_key);
    expect(b).toBe(a);
    expect(c).not.toBe(a);
  });

  it("a retry has the same key and body though the first request is answered meanwhile", async () => {
    const { first, answer } = holdFirst("/api/returns", (body) => checkout.returnBodies.push(body));
    checkout.returnErrors = [new ApiError(0, "network_error", "x")];
    const refund = async () => {
      const dlg = await openReturns();
      await lookup(dlg);
      await userEvent.type(qty(dlg, "Milk"), "1");
      await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
      return dlg;
    };
    const view = renderTill();
    await refund();
    await first;
    view.unmount(); // signed out and in again
    renderTill();
    const dlg = await refund();
    const retry = await within(dlg).findByRole("button", { name: "Retry" });
    await act(async () => answer({ id: "ret1", receipt_code: "R0002", refund_minor: 500, method: "cash", replayed_at: null }));
    await userEvent.click(retry);
    await within(dlg).findByTestId("return-refund");
    expect(checkout.returnBodies).toHaveLength(3);
    expect(checkout.returnBodies[1]).toEqual(checkout.returnBodies[0]);
    expect(checkout.returnBodies[2]).toEqual(checkout.returnBodies[0]);
  });

  it("shows the translated error when the receipt is unknown", async () => {
    checkout.lookupError = new ApiError(404, "not_found", "x");
    renderTill();
    const dlg = await openReturns();
    await userEvent.type(within(dlg).getByLabelText("Receipt code"), "NOPE{Enter}");
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("Not found");
  });

  it("no-receipt return offers cash only", async () => {
    renderTill();
    const dlg = await openReturns();
    await userEvent.click(within(dlg).getByRole("button", { name: "No receipt" }));
    expect(within(dlg).queryByLabelText("Refund method")).toBeNull();
    expect(within(dlg).getByText("Cash only")).toBeInTheDocument();
    await userEvent.type(within(dlg).getByLabelText("Product name, SKU or barcode"), "milk");
    await userEvent.click(await within(dlg).findByRole("button", { name: /Milk/ }));
    expect(within(dlg).getByRole("button", { name: "Refund" })).toBeDisabled(); // a reason is required
    await userEvent.type(within(dlg).getByLabelText("Reason"), "no receipt, damaged");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(1));
    const body = checkout.returnBodies[0];
    expect(body.method).toBe("cash");
    expect(body).not.toHaveProperty("sale_id");
    expect(body.reason).toBe("no receipt, damaged");
    expect(body.lines).toEqual([{ product_id: "p1", quantity: 1, disposition: "sellable" }]);
    expect(body.reference ?? null).toBeNull();
  });
});

describe("NoSaleDialog", () => {
  it("takes a reason, gets approval, then prints the slip", async () => {
    checkout.noSaleNeedsApproval = true;
    renderTill();
    await screen.findByRole("textbox", { name: "Scan a barcode" });
    key("F11");
    const dlg = await screen.findByRole("dialog", { name: "No sale" });
    expect(within(dlg).getByRole("button", { name: "Open drawer" })).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Reason"), "change for a customer");
    await userEvent.click(within(dlg).getByRole("button", { name: "Open drawer" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "boss");
    await userEvent.type(within(approval).getByLabelText("PIN"), "4321");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(checkout.noSales).toHaveLength(2);
    expect(checkout.noSales[1]).toMatchObject({ reason: "change for a customer", approval: { username: "boss", pin: "4321" } });
    expect(checkout.noSales[1].idempotency_key).toBe(checkout.noSales[0].idempotency_key);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("an unknown outcome locks the form, offers only Retry, and the retry reuses the key", async () => {
    let fail = true;
    const handle = checkout.handle.bind(checkout);
    checkout.handle = async (c) => {
      if (c.method === "POST" && c.path === "/api/till/no-sale" && fail) {
        fail = false;
        checkout.noSales.push((c.json ?? {}) as Record<string, unknown>);
        throw new ApiError(0, "network_error", "x");
      }
      return handle(c);
    };
    renderTill();
    await screen.findByRole("textbox", { name: "Scan a barcode" });
    key("F11");
    const dlg = await screen.findByRole("dialog", { name: "No sale" });
    await userEvent.type(within(dlg).getByLabelText("Reason"), "change");
    await userEvent.click(within(dlg).getByRole("button", { name: "Open drawer" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("did not answer");
    expect(within(dlg).getByLabelText("Reason")).toBeDisabled();
    expect(within(dlg).queryByRole("button", { name: "Open drawer" })).toBeNull();
    expect(within(dlg).getByRole("button", { name: "Cancel" })).toBeDisabled();
    key("Escape");
    expect(screen.getByRole("dialog", { name: "No sale" })).toBeInTheDocument();
    await userEvent.click(within(dlg).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(checkout.noSales).toHaveLength(2);
    expect(checkout.noSales[1]).toEqual(checkout.noSales[0]);
    expect(typeof checkout.noSales[0].idempotency_key).toBe("string");
  });

  it("a refused retry after no answer keeps the key", async () => {
    const answers = [new ApiError(0, "network_error", "x"), new ApiError(403, "forbidden", "x")];
    const handle = checkout.handle.bind(checkout);
    checkout.handle = async (c) => {
      const e = c.path === "/api/till/no-sale" ? answers.shift() : undefined;
      if (!e) return handle(c);
      checkout.noSales.push((c.json ?? {}) as Record<string, unknown>);
      throw e;
    };
    renderTill();
    await screen.findByRole("textbox", { name: "Scan a barcode" });
    key("F11");
    const dlg = await screen.findByRole("dialog", { name: "No sale" });
    await userEvent.type(within(dlg).getByLabelText("Reason"), "change");
    await userEvent.click(within(dlg).getByRole("button", { name: "Open drawer" }));
    await userEvent.click(await within(dlg).findByRole("button", { name: "Retry" }));
    await userEvent.click(await within(dlg).findByRole("button", { name: "Open drawer" }));
    await waitFor(() => expect(checkout.noSales).toHaveLength(3));
    expect(new Set(checkout.noSales.map((n) => n.idempotency_key)).size).toBe(1);
  });

  it("a retry has the same key though the first request is answered meanwhile", async () => {
    const { first, answer } = holdFirst("/api/till/no-sale", (body) => checkout.noSales.push(body));
    const later = checkout.handle;
    let calls = 0;
    checkout.handle = async (c) => {
      if (c.path === "/api/till/no-sale" && ++calls === 2) {
        checkout.noSales.push((c.json ?? {}) as Record<string, unknown>);
        throw new ApiError(0, "network_error", "x");
      }
      return later(c);
    };
    const ask = async () => {
      await screen.findByRole("textbox", { name: "Scan a barcode" });
      key("F11");
      const dlg = await screen.findByRole("dialog", { name: "No sale" });
      await userEvent.type(within(dlg).getByLabelText("Reason"), "change");
      await userEvent.click(within(dlg).getByRole("button", { name: "Open drawer" }));
      return dlg;
    };
    const view = renderTill();
    await ask();
    await first;
    view.unmount(); // signed out and in again
    renderTill();
    const retry = await within(await ask()).findByRole("button", { name: "Retry" });
    await act(async () => answer({ ...RECEIPT, kind: "no_sale", replayed_at: null }));
    await userEvent.click(retry);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(checkout.noSales).toHaveLength(3);
    expect(new Set(checkout.noSales.map((n) => n.idempotency_key)).size).toBe(1);
  });

  it("says that a repeated no-sale was already recorded, and still prints its slip", async () => {
    const handle = checkout.handle.bind(checkout);
    checkout.handle = async (c) => {
      const answer = await handle(c);
      return c.path === "/api/till/no-sale" ? { ...(answer as object), replayed_at: "2026-12-21T09:30:00Z" } : answer;
    };
    renderTill();
    await screen.findByRole("textbox", { name: "Scan a barcode" });
    key("F11");
    const dlg = await screen.findByRole("dialog", { name: "No sale" });
    await userEvent.type(within(dlg).getByLabelText("Reason"), "change");
    await userEvent.click(within(dlg).getByRole("button", { name: "Open drawer" }));
    expect(await within(dlg).findByRole("status")).toHaveTextContent(/Already recorded at .*; nothing new was recorded/);
    expect(print).toHaveBeenCalledTimes(1);
    await userEvent.click(within(dlg).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("a new no-sale after a success gets a new key", async () => {
    renderTill();
    await screen.findByRole("textbox", { name: "Scan a barcode" });
    for (const _ of [1, 2]) {
      key("F11");
      const dlg = await screen.findByRole("dialog", { name: "No sale" });
      await userEvent.type(within(dlg).getByLabelText("Reason"), "change");
      await userEvent.click(within(dlg).getByRole("button", { name: "Open drawer" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    }
    expect(checkout.noSales).toHaveLength(2);
    expect(checkout.noSales[1].idempotency_key).not.toBe(checkout.noSales[0].idempotency_key);
  });
});

describe("ReturnsScreen: refund to points", () => {
  beforeEach(() => {
    server.tenders = [...TENDERS, POINTS_TENDER];
  });
  const methods = (dlg: HTMLElement) =>
    within(within(dlg).getByLabelText("Refund method")).getAllByRole("option").map((o) => o.textContent);

  it("is not offered when the sale did not use points", async () => {
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(methods(dlg)).toEqual(["Cash", "Card"]);
  });

  it("is offered when the sale used points, and sends no reference", async () => {
    const sold = checkout.soldSale();
    checkout.soldSale = () => ({
      ...sold,
      payments: [...sold.payments, { id: "pay3", method: "points", is_cash: false, amount_minor: 200, reference: "200 pts" }],
    });
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(methods(dlg)).toEqual(["Cash", "Card", "Points"]);
    await userEvent.selectOptions(within(dlg).getByLabelText("Refund method"), "points");
    expect(within(dlg).queryByLabelText("Reference")).toBeNull();
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(1));
    expect(checkout.returnBodies[0].method).toBe("points");
    expect(checkout.returnBodies[0]).not.toHaveProperty("reference");
  });
});

describe("ReturnsScreen: gift cards and store credit", () => {
  beforeEach(() => {
    server.tenders = [...TENDERS, GIFT_TENDER, CREDIT_TENDER];
  });
  const methods = (dlg: HTMLElement) => within(within(dlg).getByLabelText("Refund method")).getAllByRole("option").map((o) => o.textContent);
  const paidBy = (method: string) => {
    const sold = checkout.soldSale();
    checkout.soldSale = () => ({ ...sold, payments: [{ id: "pay9", method, is_cash: false, amount_minor: 1000, reference: "•••• 0001" }] });
  };

  it("a sale paid with store credit offers it whatever the setting, and preselects it", async () => {
    server.storedValue = { ...server.storedValue, store_credit_refunds: "off" };
    paidBy("store_credit");
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(methods(dlg)).toEqual(["Cash", "Store credit"]);
    expect(within(dlg).getByLabelText("Refund method")).toHaveValue("store_credit");
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(1));
    expect(checkout.returnBodies[0]).toMatchObject({ method: "store_credit" });
  });

  it("shows how much may go back each way, and preselects the card", async () => {
    paidBy("gift_card");
    checkout.limits = { non_credit_max_minor: 1000, methods: [{ method: "gift_card", remaining_minor: 2000 }] };
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(within(dlg).getByLabelText("Refund method")).toHaveValue("gift_card");
    const list = within(dlg).getByRole("list", { name: "Refund limits" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Gift card: up to $20.00", "Cash: up to $10.00"]);
    expect(within(dlg).getByText(/make two returns/)).toBeInTheDocument();
  });

  it("shows no limits when the sale used no gift card, store credit or points", async () => {
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(within(dlg).queryByRole("list", { name: "Refund limits" })).toBeNull();
    expect(within(dlg).getByLabelText("Refund method")).toHaveValue("cash");
  });

  it("offers a supervisor's approval for cash above the limit, naming what is approved", async () => {
    paidBy("gift_card");
    checkout.limits = { non_credit_max_minor: 0, methods: [{ method: "gift_card", remaining_minor: 1000 }] };
    checkout.returnErrors = [new ApiError(403, "approval_required", "x", { permission: "refunds.credit_as_cash", ...checkout.limits })];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.selectOptions(within(dlg).getByLabelText("Refund method"), "cash");
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    expect(approval).toHaveTextContent("Refund gift cards, store credit or points in cash or to a bank card");
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "boss");
    await userEvent.type(within(approval).getByLabelText("PIN"), "4321");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await within(dlg).findByTestId("return-refund");
    expect(checkout.returnBodies[1]).toMatchObject({ method: "cash", approval: { username: "boss", pin: "4321" } });
    expect(checkout.returnBodies[1].idempotency_key).toBe(checkout.returnBodies[0].idempotency_key);
  });

  it("a card that cannot take the money back is not offered, and the till says to use cash", async () => {
    paidBy("gift_card");
    checkout.limits = { non_credit_max_minor: 0, methods: [] };
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(methods(dlg)).toEqual(["Cash"]);
    expect(within(dlg).getByText(/^Gift card cannot take a refund/)).toHaveTextContent("a supervisor must approve");
  });

  it("cash and the bank card share one limit line, and over it the text names both", async () => {
    const sold = checkout.soldSale();
    checkout.soldSale = () => ({
      ...sold,
      payments: [sold.payments[0], { id: "pay9", method: "gift_card", is_cash: false, amount_minor: 400, reference: "•••• 0001" }],
    });
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    const list = within(dlg).getByRole("list", { name: "Refund limits" });
    expect(within(list).getAllByRole("listitem").map((li) => li.textContent)).toEqual(["Gift card: up to $4.00", "Cash + Card: up to $6.00"]);
    expect(within(dlg).getByText(/Cash or a bank card refund over the limit needs a supervisor/)).toBeInTheDocument();
  });

  it("a free item on the gift card tells the cashier to choose cash", async () => {
    paidBy("gift_card");
    checkout.returnErrors = [new ApiError(422, "nothing_to_refund", "x")];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.type(within(dlg).getByLabelText("Gift card code"), "GIFTCARD0001");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("Choose cash");
  });

  const lookups = () => server.calls.filter((c) => c.path.endsWith("/returnable")).length;

  it("reads the limits and quantities again after a refund over the limit", async () => {
    paidBy("gift_card");
    checkout.returnErrors = [new ApiError(409, "refund_over_tender", "x")];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.type(within(dlg).getByLabelText("Gift card code"), "GIFTCARD0001");
    // meanwhile another till took one back to the card
    checkout.remaining = 2;
    checkout.limits = { non_credit_max_minor: 0, methods: [{ method: "gift_card", remaining_minor: 300 }] };
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    expect(await within(dlg).findByText("Gift card: up to $3.00")).toBeInTheDocument();
    expect(within(dlg).getByText("2 left")).toBeInTheDocument();
    expect(qty(dlg, "Milk")).toHaveValue("1"); // what was typed stays
    expect(within(dlg).getByRole("alert")).toHaveTextContent("two returns");
    expect(lookups()).toBe(2);
  });

  it("reads them again after a cancelled approval, keeping the chosen method", async () => {
    paidBy("gift_card");
    checkout.returnErrors = [new ApiError(403, "approval_required", "x", { permission: "refunds.credit_as_cash" })];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.selectOptions(within(dlg).getByLabelText("Refund method"), "cash");
    await userEvent.type(qty(dlg, "Milk"), "1");
    checkout.limits = { non_credit_max_minor: 0, methods: [{ method: "gift_card", remaining_minor: 300 }] };
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    await userEvent.click(within(approval).getByRole("button", { name: "Cancel" }));
    expect(await within(dlg).findByText("Gift card: up to $3.00")).toBeInTheDocument();
    expect(within(dlg).getByLabelText("Refund method")).toHaveValue("cash");
    expect(within(dlg).getByRole("button", { name: "Refund" })).toBeEnabled();
    expect(lookups()).toBe(2);
  });

  it("a card blocked meanwhile, or a refund over the limit, says what to do instead", async () => {
    paidBy("gift_card");
    checkout.returnErrors = [
      new ApiError(409, "stored_value_blocked", "x"),
      new ApiError(409, "refund_over_tender", "x", { method: "gift_card", available_minor: 500 }),
    ];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.type(qty(dlg, "Milk"), "1");
    for (const [i, text] of ["Choose cash instead", "two returns"].entries()) {
      await userEvent.type(within(dlg).getByLabelText("Gift card code"), "GIFTCARD0001");
      await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
      await waitFor(() => expect(checkout.returnBodies).toHaveLength(i + 1));
      expect(await within(dlg).findByRole("alert")).toHaveTextContent(text);
    }
  });

  it("offers store credit when the setting allows it, and not when it is off", async () => {
    server.storedValue = { ...server.storedValue, store_credit_refunds: "always" };
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    expect(methods(dlg)).toEqual(["Cash", "Card", "Store credit"]);
    await userEvent.selectOptions(within(dlg).getByLabelText("Refund method"), "store_credit");
    expect(within(dlg).queryByLabelText("Reference")).toBeNull();
    await userEvent.type(qty(dlg, "Milk"), "1");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(checkout.returnBodies[0]).toMatchObject({ method: "store_credit" });
    expect(checkout.returnBodies[0]).not.toHaveProperty("reference");
    expect(checkout.returnBodies[0]).not.toHaveProperty("code");
  });

  it("without a receipt offers store credit by default settings, and prints the credit note", async () => {
    checkout.receipt = { ...RECEIPT, store_credit: { code: "SCABCDEFGHJK", amount_minor: 250, expires_at: null } };
    const found = { id: "p1", sku: "MILK", name: { en: "Milk" }, unit_type: "each" };
    const attached = server.hook;
    server.hook = async (c) => (c.path === "/api/products/search" ? { items: [found], next_cursor: null } : attached(c));
    let printed = "";
    print.mockImplementation(() => void (printed = document.getElementById("receipt-print-root")?.textContent ?? ""));
    renderTill();
    const dlg = await openReturns();
    await userEvent.click(within(dlg).getByRole("button", { name: "No receipt" }));
    await userEvent.type(within(dlg).getByLabelText("Product name, SKU or barcode"), "mil");
    await userEvent.click(await within(dlg).findByRole("button", { name: /Milk/ }));
    expect(methods(dlg)).toEqual(["Cash", "Store credit"]);
    await userEvent.selectOptions(within(dlg).getByLabelText("Refund method"), "store_credit");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "faulty");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(printed).toContain("SCABCDEFGHJK");
    // the code is printed, never kept or shown on the screen
    expect(screen.getByRole("dialog").textContent).not.toContain("SCABCDEFGHJK");
    expect(JSON.stringify([{ ...localStorage }, { ...sessionStorage }])).not.toContain("SCABCDEFGHJK");
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: "Print receipt again" })).toBeEnabled();
  });

  it("a code scanned into the receipt box or the product search goes in the body only and is not kept", async () => {
    checkout.lookupError = new ApiError(404, "not_found", "x");
    const { queryClient } = renderTill();
    const dlg = await openReturns();
    await userEvent.type(within(dlg).getByLabelText("Receipt code"), "SCABCDEFGHJK{Enter}");
    expect(await within(dlg).findByRole("alert")).toBeInTheDocument();
    expect(server.calls).toContainEqual({ method: "POST", path: "/api/sales/lookup", json: { receipt_code: "SCABCDEFGHJK" } });
    const mutations = () => JSON.stringify(queryClient.getMutationCache().getAll().map((m) => m.state));
    expect(mutations()).not.toContain("SCABCDEFGHJK");
    await userEvent.click(within(dlg).getByRole("button", { name: "No receipt" }));
    const box = within(dlg).getByLabelText("Product name, SKU or barcode");
    await userEvent.type(box, "SCABCDEFGHJK");
    await waitFor(() => expect(server.calls).toContainEqual({
      method: "POST", path: "/api/products/search", json: { search: "SCABCDEFGHJK", limit: 20, status: "active" },
    }));
    await userEvent.clear(box);
    await waitFor(() => expect(JSON.stringify(queryClient.getQueryCache().getAll().map((q) => q.queryKey))).not.toContain("SCABCDEFGHJK"));
    expect(server.calls.filter((c) => c.path.includes("SCABCDEFGHJK"))).toEqual([]);
  });

  it("a refund to the gift card asks for its code, and clears it after a refusal", async () => {
    paidBy("gift_card");
    checkout.returnErrors = [new ApiError(422, "card_not_in_sale", "x")];
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.selectOptions(within(dlg).getByLabelText("Refund method"), "gift_card");
    expect(within(dlg).queryByLabelText("Reference")).toBeNull();
    await userEvent.type(qty(dlg, "Milk"), "1");
    expect(within(dlg).getByRole("button", { name: "Refund" })).toBeDisabled();
    const code = within(dlg).getByLabelText("Gift card code");
    await userEvent.type(code, "GIFTCARD0009");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("That card did not pay for this sale");
    expect(code).toHaveValue("");
    await userEvent.type(code, "GIFTCARD0001");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await within(dlg).findByTestId("return-refund");
    expect(checkout.returnBodies[1]).toMatchObject({ method: "gift_card", code: "GIFTCARD0001" });
    expect(checkout.returnBodies[1]).not.toHaveProperty("reference");
  });

  async function refundToCard() {
    paidBy("gift_card");
    renderTill();
    const dlg = await openReturns();
    await lookup(dlg);
    await userEvent.selectOptions(within(dlg).getByLabelText("Refund method"), "gift_card");
    await userEvent.type(qty(dlg, "Milk"), "1");
    return dlg;
  }
  const keys = () => checkout.returnBodies.map((b) => b.idempotency_key);

  it("a refused refund forgets its key slot, so the card's code does not linger in it", async () => {
    checkout.returnErrors = [new ApiError(422, "card_not_in_sale", "x")];
    const dlg = await refundToCard();
    for (let i = 1; i <= 2; i++) {
      await userEvent.type(within(dlg).getByLabelText("Gift card code"), "GIFTCARD0009");
      await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
      await waitFor(() => expect(checkout.returnBodies).toHaveLength(i));
    }
    expect(keys()[1]).not.toBe(keys()[0]); // the slot was empty: the same request got a new key
  });

  it("a refusal after an unanswered refund keeps the key: it may have been paid", async () => {
    checkout.returnErrors = [new ApiError(0, "network_error", "x"), new ApiError(429, "lookup_throttled", "x")];
    const dlg = await refundToCard();
    await userEvent.type(within(dlg).getByLabelText("Gift card code"), "GIFTCARD0001");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await userEvent.click(await within(dlg).findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(2));
    await userEvent.type(within(dlg).getByLabelText("Gift card code"), "GIFTCARD0001");
    await userEvent.click(within(dlg).getByRole("button", { name: "Refund" }));
    await within(dlg).findByTestId("return-refund");
    expect(new Set(keys()).size).toBe(1);
  });

  it("another return in between does not push out the key of an unanswered one", async () => {
    checkout.returnErrors = [
      new ApiError(0, "network_error", "x"), new ApiError(429, "lookup_throttled", "x"), new ApiError(422, "card_not_in_sale", "x"),
    ];
    const dlg = await refundToCard();
    const send = async (code: string, button = "Refund") => {
      if (button === "Refund") await userEvent.type(within(dlg).getByLabelText("Gift card code"), code);
      await userEvent.click(await within(dlg).findByRole("button", { name: button }));
    };
    await send("GIFTCARD0001");
    await send("GIFTCARD0001", "Retry");
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(2));
    await send("GIFTCARD0009");
    await waitFor(() => expect(checkout.returnBodies).toHaveLength(3));
    await send("GIFTCARD0001");
    await within(dlg).findByTestId("return-refund");
    const [a, b, other, c] = keys();
    expect([b, c]).toEqual([a, a]);
    expect(other).not.toBe(a);
  });
});
