import { afterEach, describe, expect, it, vi } from "vitest";
import { adjustKeys } from "../features/customers/adjustKey";
import { markdownKeys } from "../features/labels/markdownKeys";
import { answerSeen, clearManualSales, manualSaleState, sendManualSale } from "../features/manual-sales/manualSaleKey";
import { priceListKeys } from "../features/price-lists/priceListKey";
import { orderKeys } from "../features/purchasing/orderKeys";
import { stockAdjustKeys } from "../features/stock/stockAdjustKey";
import { cardAdjustKeys } from "../features/stored-value/cardAdjustKey";
import { cashMovementKeys, noSaleKeys } from "../features/till/drawerKeys";
import { paymentKey, resetPaymentKey } from "../features/till/paymentKey";
import { supplyImportKeys } from "../features/suppliers/supplyImportKey";
import { returnKeys } from "../features/till/returnKey";
import { clearSessionKeys } from "./clearKeys";

const SLOTS = [
  ["return", returnKeys],
  ["cash movement", cashMovementKeys],
  ["no-sale", noSaleKeys],
  ["price list", priceListKeys],
  ["supply import", supplyImportKeys],
  ["purchase order", orderKeys],
  ["points adjustment", adjustKeys],
  ["stock adjustment", stockAdjustKeys],
  ["set of stickers", markdownKeys],
  ["card balance adjustment", cardAdjustKeys],
] as const;
const SLIP = { occurred_at: "2026-12-20T09:30:00Z", lines: [], tenders: [], note: "slip" };

afterEach(() => {
  resetPaymentKey();
  for (const [, keys] of SLOTS) keys.clear();
  clearManualSales();
  vi.restoreAllMocks();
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

  /** The answers of the server to the next manual sales; null: none yet. */
  function serverAnswers(...answers: ([number, unknown] | null)[]) {
    const bodies: { idempotency_key: string }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation((_, init) => {
      bodies.push(JSON.parse(String(init?.body)));
      const next = answers.shift();
      return next ? Promise.resolve(new Response(JSON.stringify(next[1]), { status: next[0] })) : new Promise(() => {});
    });
    return bodies;
  }

  it.each(["being sent", "unanswered"])("keeps a manual sale that is %s for Retry, with its key", async (state) => {
    const bodies = serverAnswers(state === "unanswered" ? [502, {}] : null, null);
    const sent = sendManualSale("s1", SLIP);
    if (state === "unanswered") await sent;
    clearSessionKeys();
    expect(manualSaleState("s1").parked?.sale).toEqual(SLIP);
    expect(manualSaleState("s2").parked).toBeNull(); // another store's sales are not this one's
    void sendManualSale("s1", SLIP);
    expect(bodies[1]).toEqual(bodies[0]);
  });

  it("forgets a manual sale that was answered, once a page has shown the answer", async () => {
    const bodies = serverAnswers([201, { receipt_code: "M-1" }], [401, {}], null);
    await sendManualSale("s1", SLIP);
    clearSessionKeys();
    expect(manualSaleState("s1").recorded).toMatchObject({ receipt_code: "M-1" });
    answerSeen("s1");
    clearSessionKeys();
    expect(manualSaleState("s1")).toEqual({ parked: null, recorded: null, failure: null });
    await sendManualSale("s1", SLIP);
    expect(manualSaleState("s1").parked).toBeNull();
    void sendManualSale("s1", SLIP);
    expect(new Set(bodies.map((x) => x.idempotency_key)).size).toBe(3);
  });
});
