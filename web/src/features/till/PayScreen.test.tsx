import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { FakeCheckout, POINTS_TENDER, TENDERS } from "./checkoutTestUtils";
import { resetPaymentKey } from "./paymentKey";
import { FakeBasket } from "./sellTestUtils";
import { FakeServer, renderTill, SHIFT } from "./testUtils";
import { withoutIds } from "../../test/withoutIds";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
let basket: FakeBasket;
let checkout: FakeCheckout;
let print: ReturnType<typeof vi.spyOn>;
beforeEach(() => {
  resetPaymentKey();
  server = new FakeServer();
  server.attach(mocked);
  server.signedIn = true;
  server.shift = { ...SHIFT };
  server.tenders = TENDERS;
  basket = new FakeBasket();
  checkout = new FakeCheckout();
  checkout.attach(server, basket);
  print = vi.spyOn(window, "print").mockImplementation(() => {});
});
afterEach(() => {
  window.dispatchEvent(new Event("afterprint")); // the print root goes away when printing ends
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const key = (k: string) => fireEvent.keyDown(document.activeElement ?? document.body, { key: k });
async function scan(code: string) {
  await userEvent.type(await screen.findByRole("textbox", { name: "Scan a barcode" }), `${code}{Enter}`);
}
async function openPay(code = "111") {
  await scan(code);
  await screen.findByText(code === "111" ? "Milk" : "Bread");
  await waitFor(() => expect(screen.getByRole("button", { name: /^Pay/ })).toBeEnabled());
  key("F12");
  return screen.findByRole("dialog", { name: "Payment" });
}
async function addTender(dlg: HTMLElement, name: string, amount: string, reference?: string) {
  await userEvent.click(within(dlg).getByRole("button", { name }));
  const field = within(dlg).getByLabelText("Amount");
  await userEvent.clear(field);
  await userEvent.type(field, amount);
  if (reference !== undefined) await userEvent.type(within(dlg).getByLabelText("Reference"), reference);
  await userEvent.click(within(dlg).getByRole("button", { name: "Add payment" }));
}

describe("PayScreen", () => {
  it("retry after network error reuses idempotency key", async () => {
    checkout.completeErrors = [new ApiError(0, "network_error", "x")];
    renderTill();
    const dlg = await openPay();
    await addTender(dlg, "Cash", "5.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    expect(await within(dlg).findByText("Checking…")).toBeInTheDocument();
    await waitFor(() => expect(checkout.completes).toHaveLength(2), { timeout: 3000 });
    const [a, b] = checkout.completes;
    expect(a.idempotency_key).toBeTruthy();
    expect(b.idempotency_key).toBe(a.idempotency_key);
    expect(Object.keys(a).sort()).toEqual(["basket_id", "expected_total_minor", "idempotency_key", "tenders"]);
    expect(b).toEqual(a);
    expect(a.tenders).toEqual([{ method: "cash", amount_minor: 500 }]);
    await screen.findByTestId("pay-change");
  });

  it("a free basket completes without a payment", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    basket.forcedTotal = 0;
    const dlg = await openPay("333");
    expect(within(dlg).getByTestId("pay-total")).toHaveTextContent("$0.00");
    const done = within(dlg).getByRole("button", { name: "Complete sale" });
    await waitFor(() => expect(done).toHaveFocus());
    await userEvent.click(done);
    await waitFor(() => expect(checkout.completes).toHaveLength(1));
    expect(checkout.completes[0]).toMatchObject({ tenders: [], expected_total_minor: 0 });
    expect(await screen.findByTestId("pay-change")).toHaveTextContent("$0.00");
  });

  it("with something to pay, Complete sale waits for a payment", async () => {
    renderTill();
    const dlg = await openPay();
    expect(within(dlg).getByRole("button", { name: "Complete sale" })).toBeDisabled();
  });

  it("after 4 retries it offers a manual retry with the same key, and a 5xx counts as unknown", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    checkout.completeErrors = [
      new ApiError(0, "network_error", "x"), new ApiError(502, "http_502", "x"), new ApiError(503, "http_503", "x"),
      new ApiError(200, "invalid_response", "x"), new ApiError(504, "http_504", "x"),
    ];
    renderTill();
    await user.type(await screen.findByRole("textbox", { name: "Scan a barcode" }), "111{Enter}");
    await screen.findByText("Milk");
    key("F12");
    const dlg = await screen.findByRole("dialog", { name: "Payment" });
    await user.click(within(dlg).getByRole("button", { name: "Cash" }));
    await user.click(within(dlg).getByRole("button", { name: /^Exact/ }));
    await user.click(within(dlg).getByRole("button", { name: "Add payment" }));
    await user.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await vi.advanceTimersByTimeAsync(500);
    await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(4000);
    const retry = await within(dlg).findByRole("button", { name: "Retry" });
    expect(checkout.completes).toHaveLength(5);
    await user.click(retry);
    await screen.findByTestId("pay-change");
    expect(checkout.completes).toHaveLength(6);
    expect(new Set(checkout.completes.map((c) => c.idempotency_key)).size).toBe(1);
  });

  it("a refused payment shows the translated error and is not retried", async () => {
    checkout.completeErrors = [new ApiError(422, "underpaid", "x")];
    renderTill();
    const dlg = await openPay();
    await addTender(dlg, "Cash", "5.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent(/./);
    await new Promise((r) => setTimeout(r, 700));
    expect(checkout.completes).toHaveLength(1);
    expect(within(dlg).queryByText("Checking…")).toBeNull();
  });

  it("total_changed shows the new total, clears the payments and does not lock to Retry", async () => {
    checkout.completeErrors = [new ApiError(409, "total_changed", "x", { total_minor: 300 })];
    renderTill();
    const dlg = await openPay();
    await addTender(dlg, "Cash", "2.50");
    basket.forcedTotal = 300; // the promotion has ended
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent(
      "The total changed to $3.00 (a promotion started or ended). Check with the customer. If a card was already charged, adjust or cancel it on the card terminal.",
    );
    expect(within(dlg).getByTestId("pay-total")).toHaveTextContent("$3.00");
    expect(within(dlg).getByTestId("pay-remaining")).toHaveTextContent("$3.00");
    expect(within(dlg).queryByRole("list", { name: "Payments" })).toBeNull();
    expect(within(dlg).queryByRole("button", { name: "Retry" })).toBeNull();
    expect(within(dlg).getByRole("button", { name: "Complete sale" })).toBeDisabled();
    expect(within(dlg).getByRole("button", { name: "Cash" })).toBeEnabled();
    // the basket behind the dialog is read again
    await waitFor(() => expect(screen.getByRole("group", { name: "Total", hidden: true })).toHaveTextContent("$3.00"));
    await addTender(dlg, "Cash", "3.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await screen.findByTestId("pay-change");
    const [a, b] = checkout.completes;
    expect(checkout.completes).toHaveLength(2);
    expect(b.idempotency_key).toBe(a.idempotency_key);
    expect([a.expected_total_minor, b.expected_total_minor]).toEqual([250, 300]);
  });

  it("new basket gets new key", async () => {
    renderTill();
    let dlg = await openPay();
    await addTender(dlg, "Cash", "5.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await screen.findByTestId("pay-change");
    await userEvent.click(within(dlg).getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    window.dispatchEvent(new Event("afterprint")); // the printer is done: its receipt leaves the page
    basket.id = "b2";
    dlg = await openPay("333");
    await addTender(dlg, "Cash", "5.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await screen.findByTestId("pay-change");
    expect(checkout.completes.map((c) => c.basket_id)).toEqual(["b1", "b2"]);
    expect(checkout.completes[0].idempotency_key).not.toBe(checkout.completes[1].idempotency_key);
  });

  it("after the retries run out, payments and tenders are locked and Retry still sends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    checkout.completeErrors = Array.from({ length: 5 }, () => new ApiError(0, "network_error", "x"));
    renderTill();
    await user.type(await screen.findByRole("textbox", { name: "Scan a barcode" }), "111{Enter}");
    await screen.findByText("Milk");
    key("F12");
    const dlg = await screen.findByRole("dialog", { name: "Payment" });
    await user.click(within(dlg).getByRole("button", { name: "Cash" }));
    await user.click(within(dlg).getByRole("button", { name: /^Exact/ }));
    await user.click(within(dlg).getByRole("button", { name: "Add payment" }));
    await user.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    for (const ms of [500, 1000, 2000, 4000]) await vi.advanceTimersByTimeAsync(ms);
    const retry = await within(dlg).findByRole("button", { name: "Retry" });
    expect(within(dlg).getByRole("button", { name: "Remove Cash payment" })).toBeDisabled();
    for (const name of ["Cash", "Card", "Voucher"]) expect(within(dlg).getByRole("button", { name })).toBeDisabled();
    await user.click(retry);
    await screen.findByTestId("pay-change");
    expect(checkout.completes).toHaveLength(6);
    expect(checkout.completes[5]).toEqual(checkout.completes[0]);
  });

  it("closing and reopening the same basket keeps its key", async () => {
    checkout.completeErrors = [new ApiError(0, "network_error", "x"), new ApiError(0, "network_error", "x"), new ApiError(0, "network_error", "x"), new ApiError(0, "network_error", "x"), new ApiError(0, "network_error", "x")];
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderTill();
    await user.type(await screen.findByRole("textbox", { name: "Scan a barcode" }), "111{Enter}");
    await screen.findByText("Milk");
    key("F12");
    let dlg = await screen.findByRole("dialog", { name: "Payment" });
    await user.click(within(dlg).getByRole("button", { name: "Cash" }));
    await user.click(within(dlg).getByRole("button", { name: /^Exact/ }));
    await user.click(within(dlg).getByRole("button", { name: "Add payment" }));
    await user.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    for (const ms of [500, 1000, 2000, 4000]) await vi.advanceTimersByTimeAsync(ms);
    await within(dlg).findByRole("button", { name: "Retry" });
    await user.click(within(dlg).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    key("F12");
    dlg = await screen.findByRole("dialog", { name: "Payment" });
    await user.click(within(dlg).getByRole("button", { name: "Cash" }));
    await user.click(within(dlg).getByRole("button", { name: /^Exact/ }));
    await user.click(within(dlg).getByRole("button", { name: "Add payment" }));
    await user.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await screen.findByTestId("pay-change");
    expect(new Set(checkout.completes.map((c) => c.idempotency_key)).size).toBe(1);
  });

  it("a basket that was paid in another way says so, prints its receipt and is gone", async () => {
    // The answer to the first payment was lost, and the cashier typed another one.
    checkout.completeErrors = [new ApiError(409, "idempotency_conflict", "x", { sale_id: "sale-9", receipt_code: "T1-000009" })];
    renderTill();
    const dlg = await openPay();
    await addTender(dlg, "Cash", "5.00");
    basket.finish(); // for the server the sale is done
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    const told = await screen.findByRole("alert");
    expect(told).toHaveTextContent("T1-000009");
    expect(told).toHaveTextContent("Do not take the money again");
    expect(screen.queryByRole("button", { name: "Complete sale" })).toBeNull();
    await waitFor(() => expect(checkout.receiptCalls).toEqual(["POST /api/sales/sale-9/receipt"]));
    await userEvent.click(within(screen.getByRole("dialog", { name: "Payment" })).getByRole("button", { name: "Done" }));
    // Not offered again, and the next basket has a key of its own.
    expect(screen.getByRole("button", { name: /^Pay/ })).toBeDisabled();
    window.dispatchEvent(new Event("afterprint"));
    const next = await openPay();
    await addTender(next, "Cash", "5.00");
    await userEvent.click(within(next).getByRole("button", { name: "Complete sale" }));
    await screen.findByTestId("pay-change");
    expect(checkout.completes[1].idempotency_key).not.toBe(checkout.completes[0].idempotency_key);
  });

  it("card-number-looking reference blocked locally", async () => {
    renderTill();
    const dlg = await openPay();
    await userEvent.click(within(dlg).getByRole("button", { name: "Card" }));
    await userEvent.clear(within(dlg).getByLabelText("Amount"));
    await userEvent.type(within(dlg).getByLabelText("Amount"), "2.50");
    await userEvent.type(within(dlg).getByLabelText("Reference"), "4539 1488 0343 6467");
    expect(within(dlg).getByRole("alert")).toHaveTextContent("card number");
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Reference"), "{Enter}");
    expect(within(dlg).queryByRole("list", { name: "Payments" })).toBeNull();
    expect(within(dlg).getByRole("button", { name: "Complete sale" })).toBeDisabled();
    expect(checkout.completes).toHaveLength(0);
    await userEvent.clear(within(dlg).getByLabelText("Reference"));
    await userEvent.type(within(dlg).getByLabelText("Reference"), "AUTH-77");
    expect(within(dlg).queryByRole("alert")).toBeNull();
    await userEvent.click(within(dlg).getByRole("button", { name: "Add payment" }));
    expect(within(dlg).getByRole("list", { name: "Payments" })).toHaveTextContent("AUTH-77");
    expect(withoutIds(mocked.mock.calls)).not.toContain("4539");
  });

  it("a recorded tender that needs a reference cannot be added without one", async () => {
    renderTill();
    const dlg = await openPay();
    await userEvent.click(within(dlg).getByRole("button", { name: "Card" }));
    await userEvent.clear(within(dlg).getByLabelText("Amount"));
    await userEvent.type(within(dlg).getByLabelText("Amount"), "2.50");
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Reference"), "X1");
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeEnabled();
  });

  it("change shown in large figures after settle", async () => {
    renderTill();
    const dlg = await openPay();
    await addTender(dlg, "Cash", "10.00");
    expect(within(dlg).queryByTestId("pay-change")).toBeNull();
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    const change = await screen.findByTestId("pay-change");
    expect(change).toHaveTextContent("$7.50");
    expect(change).toHaveClass("pay-figure--large");
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(checkout.receiptCalls).toEqual(["POST /api/sales/sale1/receipt"]);
    const css = readFileSync("src/features/till/till.css", "utf8");
    const rule = /\.pay-figure--large\s*\{[^}]*font-size:\s*([0-9.]+)rem/.exec(css);
    expect(Number(rule?.[1])).toBeGreaterThanOrEqual(4);
  });

  it("split tender remaining updates", async () => {
    basket.forcedTotal = 1000;
    renderTill();
    const dlg = await openPay();
    expect(within(dlg).getByTestId("pay-remaining")).toHaveTextContent("$10.00");
    await addTender(dlg, "Card", "4.00", "AUTH-1");
    expect(within(dlg).getByTestId("pay-remaining")).toHaveTextContent("$6.00");
    expect(within(dlg).getByRole("button", { name: "Complete sale" })).toBeDisabled();
    await addTender(dlg, "Cash", "6.00");
    expect(within(dlg).getByTestId("pay-remaining")).toHaveTextContent("$0.00");
    expect(within(dlg).getByRole("button", { name: "Complete sale" })).toBeEnabled();
    await userEvent.click(within(dlg).getByRole("button", { name: "Remove Cash payment" }));
    expect(within(dlg).getByTestId("pay-remaining")).toHaveTextContent("$6.00");
    await addTender(dlg, "Cash", "6.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await screen.findByTestId("pay-change");
    expect(checkout.completes[0].tenders).toEqual([
      { method: "card", amount_minor: 400, reference: "AUTH-1" },
      { method: "cash", amount_minor: 600 },
    ]);
  });

  it("cash quick amounts: exact, then round amounts from the denominations", async () => {
    basket.forcedTotal = 1002; // the cash increment is 5: 10.00 is due in cash
    server.denominations = [2000, 1000, 500];
    renderTill();
    const dlg = await openPay();
    await userEvent.click(within(dlg).getByRole("button", { name: "Cash" }));
    const quick = within(dlg).getByRole("group", { name: "Quick amounts" });
    expect(within(quick).getAllByRole("button").map((b) => b.textContent)).toEqual(["Exact $10.00", "$15.00", "$20.00"]);
    await userEvent.click(within(quick).getByRole("button", { name: "$20.00" }));
    expect(within(dlg).getByLabelText("Amount")).toHaveValue("20.00");
  });

  it("refuses more tenders than the server takes, and a non-cash tender above what is left", async () => {
    basket.forcedTotal = 1000;
    renderTill();
    const dlg = await openPay();
    await userEvent.click(within(dlg).getByRole("button", { name: "Voucher" }));
    await userEvent.clear(within(dlg).getByLabelText("Amount"));
    await userEvent.type(within(dlg).getByLabelText("Amount"), "10.01");
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeDisabled();
    for (let i = 0; i < 10; i++) {
      await userEvent.click(within(dlg).getByRole("button", { name: "Voucher" }));
      await userEvent.clear(within(dlg).getByLabelText("Amount"));
      await userEvent.type(within(dlg).getByLabelText("Amount"), "0.50");
      await userEvent.click(within(dlg).getByRole("button", { name: "Add payment" }));
    }
    expect(within(dlg).getAllByRole("listitem")).toHaveLength(10);
    for (const name of ["Cash", "Card", "Voucher"]) expect(within(dlg).getByRole("button", { name })).toBeDisabled();
  });

  it("pay is refused while scans are pending, and with an empty basket", async () => {
    renderTill();
    await screen.findByRole("textbox", { name: "Scan a barcode" });
    key("F12");
    expect(screen.queryByRole("dialog")).toBeNull();
    await scan("111");
    await screen.findByText("Milk");
    let release!: () => void;
    basket.scanGate = () => new Promise<void>((r) => (release = r));
    await scan("333");
    key("F12");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByRole("status", { name: "Notice" })).toHaveTextContent("still being processed");
    expect(screen.getByRole("button", { name: /^Pay/ })).toBeDisabled();
    release();
    await waitFor(() => expect(screen.getByRole("button", { name: /^Pay/ })).toBeEnabled());
    key("F12");
    expect(await screen.findByRole("dialog", { name: "Payment" })).toBeInTheDocument();
  });

  it("Reprint last asks a supervisor (it opens the drawer) and prints the server's copy", async () => {
    renderTill();
    const reprint = await screen.findByRole("button", { name: "Reprint last" });
    expect(reprint).toBeDisabled();
    const dlg = await openPay();
    await addTender(dlg, "Cash", "5.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await screen.findByTestId("pay-change");
    await userEvent.click(within(dlg).getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(reprint).toBeEnabled();
    print.mockClear();
    await userEvent.click(reprint);
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    expect(print).not.toHaveBeenCalled();
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "boss");
    await userEvent.type(within(approval).getByLabelText("PIN"), "4321");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(print).toHaveBeenCalledTimes(1));
    expect(checkout.receiptCalls).toEqual([
      "POST /api/sales/sale1/receipt",
      "POST /api/sales/sale1/receipt",
      "POST /api/sales/sale1/receipt +approval",
    ]);
    expect(document.getElementById("receipt-print-root")?.textContent).toContain("COPY");
  });
});

describe("PayScreen: points", () => {
  beforeEach(() => {
    server.tenders = [...TENDERS, POINTS_TENDER];
  });

  it("the points tender is hidden without a member", async () => {
    renderTill();
    const dlg = await openPay();
    await within(dlg).findByRole("button", { name: "Cash" });
    expect(within(dlg).queryByRole("button", { name: "Points" })).toBeNull();
  });

  it("is hidden while loyalty is off", async () => {
    basket.memberId = "c1";
    basket.members[0].points = null as unknown as number;
    renderTill();
    const dlg = await openPay();
    await within(dlg).findByRole("button", { name: "Cash" });
    expect(within(dlg).queryByRole("button", { name: "Points" })).toBeNull();
  });

  it("shows the balance and the maximum, and sends the amount with no reference", async () => {
    basket.memberId = "c1"; // 250 points: at most 2.00 of the 2.50
    renderTill();
    const dlg = await openPay();
    await userEvent.click(await within(dlg).findByRole("button", { name: "Points" }));
    expect(within(dlg).getByText(/250 points/)).toHaveTextContent("$2.00");
    expect(within(dlg).getByLabelText("Amount")).toHaveValue("2.00");
    expect(within(dlg).queryByLabelText("Reference")).toBeNull();
    await userEvent.click(within(dlg).getByRole("button", { name: "Add payment" }));
    await addTender(dlg, "Cash", "0.50");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await waitFor(() => expect(checkout.completes).toHaveLength(1));
    expect(checkout.completes[0].tenders).toEqual([{ method: "points", amount_minor: 200 }, { method: "cash", amount_minor: 50 }]);
  });

  it("refuses an amount that is not a whole number of points", async () => {
    basket.memberId = "c1";
    server.loyalty = { ...server.loyalty, redeem_value_minor: 500 }; // 100 points = 5.00: only steps of 0.05
    renderTill();
    const dlg = await openPay();
    await userEvent.click(await within(dlg).findByRole("button", { name: "Points" }));
    const amount = within(dlg).getByLabelText("Amount");
    await userEvent.clear(amount);
    await userEvent.type(amount, "1.03");
    expect(within(dlg).getByText("That amount is not a whole number of points")).toBeInTheDocument();
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeDisabled();
  });

  it("refuses more than the balance covers, and too few points", async () => {
    basket.memberId = "c1";
    basket.members[0].points = 150; // at most 1.00 in whole blocks
    server.loyalty = { ...server.loyalty, min_redeem_points: 120 };
    renderTill();
    const dlg = await openPay();
    await userEvent.click(await within(dlg).findByRole("button", { name: "Points" }));
    expect(within(dlg).getByText("At least 120 points must be used")).toBeInTheDocument(); // the prefilled 1.00
    const amount = within(dlg).getByLabelText("Amount");
    await userEvent.clear(amount);
    await userEvent.type(amount, "1.60");
    expect(within(dlg).getByText("The member does not have enough points")).toBeInTheDocument();
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeDisabled();
  });

  it("points_insufficient shows the server's balance and drops the points payment", async () => {
    basket.memberId = "c1";
    checkout.completeErrors = [new ApiError(409, "points_insufficient", "x", { balance: 100 })];
    renderTill();
    const dlg = await openPay();
    await userEvent.click(await within(dlg).findByRole("button", { name: "Points" }));
    await userEvent.click(within(dlg).getByRole("button", { name: "Add payment" }));
    await addTender(dlg, "Cash", "0.50");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("does not have enough points");
    expect(within(dlg).queryByRole("button", { name: "Remove Points payment" })).toBeNull();
    await userEvent.click(within(dlg).getByRole("button", { name: "Points" }));
    expect(within(dlg).getByText(/100 points/)).toHaveTextContent("$1.00");
  });
});
