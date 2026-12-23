import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { FakeCheckout, TENDERS } from "./checkoutTestUtils";
import { resetPaymentKey } from "./paymentKey";
import { FakeBasket } from "./sellTestUtils";
import { FakeServer, renderTill, SHIFT } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
let basket: FakeBasket;
beforeEach(() => {
  resetPaymentKey();
  server = new FakeServer();
  server.attach(mocked);
  server.signedIn = true;
  server.shift = { ...SHIFT };
  server.tenders = TENDERS;
  basket = new FakeBasket();
  new FakeCheckout().attach(server, basket);
});
afterEach(() => vi.restoreAllMocks());

async function openDialog() {
  await screen.findByRole("textbox", { name: "Scan a barcode" });
  const event = new KeyboardEvent("keydown", { key: "F1", bubbles: true, cancelable: true });
  fireEvent(document.activeElement ?? document.body, event);
  expect(event.defaultPrevented).toBe(true); // never the browser's help page
  return screen.findByRole("dialog", { name: "Gift card" });
}
async function check(dlg: HTMLElement, code: string) {
  await userEvent.type(within(dlg).getByLabelText("Gift card code"), `${code}{Enter}`);
}
const amountIn = (dlg: HTMLElement) => within(dlg).findByLabelText("Amount to load");

describe("CardLoadDialog", () => {
  it("shows the card's status and balance, keeps the code off the screen, and adds a load row", async () => {
    renderTill();
    const dlg = await openDialog();
    await check(dlg, "giftcard0001");
    expect(await within(dlg).findByText("•••• 0001")).toBeInTheDocument();
    expect(within(dlg).getByText("Active")).toBeInTheDocument();
    expect(within(dlg).getByText("$20.00")).toBeInTheDocument();
    expect(within(dlg).getByLabelText("Gift card code")).toHaveValue("");
    expect(document.body.textContent?.toLowerCase()).not.toContain("giftcard0001");
    await userEvent.type(await amountIn(dlg), "15.00");
    await userEvent.click(within(dlg).getByRole("button", { name: "Add to basket" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(server.posts("/api/baskets/current/card-loads")[0].json).toEqual({ code: "giftcard0001", amount_minor: 1500 });
    const table = screen.getByRole("table", { name: "Basket" });
    expect(within(table).getByText(/Gift card load/)).toHaveTextContent("•••• 0001");
    expect(within(table).getByText("$15.00")).toBeInTheDocument();
    // a basket with only a load can be paid, and the code is not kept anywhere
    expect(screen.getByRole("button", { name: /^Pay/ })).toBeEnabled();
    expect(JSON.stringify([{ ...localStorage }, { ...sessionStorage }])).not.toMatch(/giftcard0001/i);
    await userEvent.click(within(table).getByRole("button", { name: "Remove gift card load •••• 0001" }));
    await waitFor(() => expect(within(table).queryByText(/Gift card load/)).toBeNull());
  });

  it("refuses an amount over the maximum balance or under the minimum load", async () => {
    server.storedValue = { ...server.storedValue, gift_card_max_balance_minor: 5000, gift_card_min_load_minor: 500 };
    renderTill();
    const dlg = await openDialog();
    await check(dlg, "GIFTCARD0001"); // holds 20.00: at most 30.00 more
    const amount = await amountIn(dlg);
    expect(within(dlg).getByText("From $5.00 to $30.00")).toBeInTheDocument();
    await userEvent.type(amount, "30.01");
    expect(within(dlg).getByRole("alert")).toHaveTextContent("From $5.00 to $30.00");
    expect(within(dlg).getByRole("button", { name: "Add to basket" })).toBeDisabled();
    await userEvent.clear(amount);
    await userEvent.type(amount, "4.99");
    expect(within(dlg).getByRole("button", { name: "Add to basket" })).toBeDisabled();
    await userEvent.clear(amount);
    await userEvent.type(amount, "30.00");
    expect(within(dlg).getByRole("button", { name: "Add to basket" })).toBeEnabled();
    expect(server.posts("/api/baskets/current/card-loads")).toHaveLength(0);
  });

  it("refuses a store credit note, a blocked card and a card that cannot be reloaded", async () => {
    server.storedValue = { ...server.storedValue, gift_card_reload: false };
    basket.cards[1].status = "blocked";
    renderTill();
    const dlg = await openDialog();
    for (const [code, message] of [
      ["SCNOTE000001", "That code is not a gift card"],
      ["GIFTCARD0002", "The card is blocked"],
      ["GIFTCARD0001", "Gift cards cannot be reloaded here"],
    ]) {
      await check(dlg, code);
      expect(await within(dlg).findByText(message)).toBeInTheDocument();
      expect(within(dlg).queryByLabelText("Amount to load")).toBeNull();
    }
  });

  it("says to wait when too many unknown codes were tried", async () => {
    basket.cardError = new ApiError(429, "lookup_throttled", "x");
    renderTill();
    const dlg = await openDialog();
    await check(dlg, "NOSUCHCARD");
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("Too many unknown card codes — wait a few minutes");
  });

  it("an unanswered load closes the dialog and asks to check the basket before adding again", async () => {
    renderTill();
    const dlg = await openDialog();
    await check(dlg, "GIFTCARD0001");
    await userEvent.type(await amountIn(dlg), "15.00");
    basket.cardError = new ApiError(0, "network_error", "x");
    await userEvent.click(within(dlg).getByRole("button", { name: "Add to basket" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("status", { name: "Notice" })).toHaveTextContent("Check the basket before adding the card again");
    expect(server.posts("/api/baskets/current/card-loads")).toHaveLength(1);
    // opened again, nothing is left of the card: it has to be scanned anew
    const again = await openDialog();
    expect(within(again).queryByLabelText("Amount to load")).toBeNull();
  });
});
