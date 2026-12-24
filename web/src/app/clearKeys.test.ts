import { afterEach, describe, expect, it } from "vitest";
import { adjustKeys } from "../features/customers/adjustKey";
import {
  clearManualSales, manualSaleRecorded, manualSaleRefused, manualSaleUnanswered, pendingManualSale, sendManualSale,
} from "../features/manual-sales/manualSaleKey";
import { priceListKeys } from "../features/price-lists/priceListKey";
import { stockAdjustKeys } from "../features/stock/stockAdjustKey";
import { cardAdjustKeys } from "../features/stored-value/cardAdjustKey";
import { cashMovementKeys, noSaleKeys } from "../features/till/drawerKeys";
import { paymentKey, resetPaymentKey } from "../features/till/paymentKey";
import { returnKeys } from "../features/till/returnKey";
import { clearSessionKeys } from "./clearKeys";

const SLOTS = [
  ["return", returnKeys],
  ["cash movement", cashMovementKeys],
  ["no-sale", noSaleKeys],
  ["price list", priceListKeys],
  ["points adjustment", adjustKeys],
  ["stock adjustment", stockAdjustKeys],
  ["card balance adjustment", cardAdjustKeys],
] as const;
const SLIP = { occurred_at: "2026-12-20T09:30:00Z", lines: [], tenders: [], note: "slip" };

afterEach(() => {
  resetPaymentKey();
  for (const [, keys] of SLOTS) keys.clear();
  clearManualSales();
});

describe("clearSessionKeys (M13)", () => {
  it.each(SLOTS)("keeps the key of a %s that is unanswered or being sent, and only those", (_, keys) => {
    const unsure = keys.send("unsure");
    keys.unanswered("unsure");
    const sending = keys.send("sending");
    const settled = keys.send("settled");
    keys.recorded("settled");
    clearSessionKeys();
    expect(keys.send("unsure")).toBe(unsure);
    expect(keys.send("sending")).toBe(sending);
    expect(keys.send("settled")).not.toBe(settled);
  });

  it("forgets the payment key: a basket is paid only once, whatever the key", () => {
    const key = paymentKey("b1");
    clearSessionKeys();
    expect(paymentKey("b1")).not.toBe(key);
  });

  it.each(["being sent", "unanswered"])("keeps a manual sale that is %s for Retry, with its key", (state) => {
    const body = sendManualSale(SLIP);
    if (state === "unanswered") manualSaleUnanswered(SLIP);
    clearSessionKeys();
    expect(pendingManualSale()).toEqual(SLIP);
    expect(sendManualSale(SLIP)).toEqual(body);
  });

  it("forgets a manual sale that was answered", () => {
    const first = sendManualSale(SLIP).idempotency_key;
    manualSaleRecorded(SLIP);
    expect(pendingManualSale()).toBeNull();
    const second = sendManualSale(SLIP).idempotency_key;
    manualSaleRefused(SLIP, { access: true });
    expect(pendingManualSale()).toBeNull();
    clearSessionKeys();
    expect(new Set([first, second, sendManualSale(SLIP).idempotency_key]).size).toBe(3);
  });
});
