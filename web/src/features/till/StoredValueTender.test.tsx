import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { CREDIT_TENDER, FakeCheckout, GIFT_TENDER, TENDERS } from "./checkoutTestUtils";
import { resetPaymentKey } from "./paymentKey";
import { FakeBasket } from "./sellTestUtils";
import { FakeServer, renderTill, SHIFT } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
let basket: FakeBasket;
let checkout: FakeCheckout;
beforeEach(() => {
  resetPaymentKey();
  server = new FakeServer();
  server.attach(mocked);
  server.signedIn = true;
  server.shift = { ...SHIFT };
  server.tenders = [...TENDERS, GIFT_TENDER, CREDIT_TENDER];
  basket = new FakeBasket();
  checkout = new FakeCheckout();
  checkout.attach(server, basket);
  vi.spyOn(window, "print").mockImplementation(() => {});
});
afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  vi.restoreAllMocks();
});

/** A basket of `n` milks (2.50 each) on the pay screen. */
async function openPay(n = 1) {
  for (let i = 0; i < n; i++) await userEvent.type(await screen.findByRole("textbox", { name: "Scan a barcode" }), "111{Enter}");
  await waitFor(() => expect(screen.getAllByText("Milk")).toHaveLength(n));
  await waitFor(() => expect(screen.getByRole("button", { name: /^Pay/ })).toBeEnabled());
  fireEvent.keyDown(document.activeElement ?? document.body, { key: "F12" });
  return screen.findByRole("dialog", { name: "Payment" });
}
async function check(dlg: HTMLElement, tender: string, code: string) {
  await userEvent.click(within(dlg).getByRole("button", { name: tender }));
  await userEvent.type(within(dlg).getByLabelText("Card code"), `${code}{Enter}`);
}
const amount = (dlg: HTMLElement) => within(dlg).findByLabelText("Amount");
const addPayment = (dlg: HTMLElement) => userEvent.click(within(dlg).getByRole("button", { name: "Add payment" }));

describe("StoredValueTender", () => {
  it("defaults to the remaining amount when the card holds more", async () => {
    renderTill();
    const dlg = await openPay(); // 2.50; the card holds 20.00
    await check(dlg, "Gift card", "GIFTCARD0001");
    expect(await amount(dlg)).toHaveValue("2.50");
    expect(within(dlg).getByText("•••• 0001")).toBeInTheDocument();
    expect(within(dlg).getByText("$20.00")).toBeInTheDocument();
    expect(within(dlg).getByLabelText("Card code")).toHaveValue("");
    expect(document.body.textContent).not.toContain("GIFTCARD0001");
    await addPayment(dlg);
    expect(within(dlg).getByRole("list", { name: "Payments" })).toHaveTextContent("•••• 0001");
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    await within(dlg).findByTestId("pay-change");
    expect(checkout.completes[0].tenders).toEqual([{ method: "gift_card", amount_minor: 250, code: "GIFTCARD0001" }]);
  });

  it("defaults to the balance when the card holds less, and takes no more than that", async () => {
    renderTill();
    const dlg = await openPay(); // the note holds 1.00
    await check(dlg, "Store credit", "SCNOTE000001");
    const field = await amount(dlg);
    expect(field).toHaveValue("1.00");
    await userEvent.clear(field);
    await userEvent.type(field, "1.01");
    expect(within(dlg).getByRole("alert")).toHaveTextContent("The card holds only $1.00");
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeDisabled();
    await userEvent.clear(field);
    await userEvent.type(field, "1.00");
    await addPayment(dlg);
    expect(within(dlg).getByTestId("pay-remaining")).toHaveTextContent("$1.50");
    // the same note cannot pay twice
    await check(dlg, "Store credit", "SCNOTE000001");
    expect(await within(dlg).findByText("The same card can pay only once in a sale")).toBeInTheDocument();
  });

  it("cards pay for goods only, never for a card load", async () => {
    basket.cardLoads = [{ id: "cl9", code_masked: "•••• 0002", amount_minor: 1000 }];
    renderTill();
    const dlg = await openPay(); // total 12.50, goods 2.50
    await check(dlg, "Gift card", "GIFTCARD0001");
    const field = await amount(dlg);
    expect(field).toHaveValue("2.50");
    await userEvent.clear(field);
    await userEvent.type(field, "2.51");
    expect(within(dlg).getByRole("alert")).toHaveTextContent("Cards can pay at most $2.50 here");
    expect(within(dlg).getByRole("button", { name: "Add payment" })).toBeDisabled();
  });

  it("refuses the wrong kind, an unsold card and an empty card", async () => {
    basket.cards[2].balance_minor = 0;
    renderTill();
    const dlg = await openPay();
    for (const [tender, code, message] of [
      ["Gift card", "SCNOTE000001", "That code is not a gift card"],
      ["Store credit", "GIFTCARD0001", "That code is a gift card, not store credit"],
      ["Gift card", "GIFTCARD0002", "The card has not been activated"],
      ["Store credit", "SCNOTE000001", "The card holds only $0.00"],
    ]) {
      await check(dlg, tender, code);
      expect(await within(dlg).findByText(message)).toBeInTheDocument();
      expect(within(dlg).queryByLabelText("Amount")).toBeNull();
    }
  });

  it("insufficient balance shows the server's figure and keeps the screen editable", async () => {
    checkout.completeErrors = [new ApiError(409, "stored_value_insufficient", "x", { balance_minor: 60 })];
    renderTill();
    const dlg = await openPay();
    await check(dlg, "Gift card", "GIFTCARD0001");
    await amount(dlg);
    await addPayment(dlg);
    await userEvent.click(within(dlg).getByRole("button", { name: "Complete sale" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("The card holds only $0.60");
    expect(within(dlg).queryByRole("list", { name: "Payments" })).toBeNull();
    expect(within(dlg).getByRole("button", { name: "Gift card" })).toBeEnabled();
    expect(within(dlg).getByRole("button", { name: "Close" })).toBeEnabled();
    expect(within(dlg).queryByText("Checking…")).toBeNull();
    expect(checkout.completes).toHaveLength(1); // a definite refusal: no retry
  });
});
