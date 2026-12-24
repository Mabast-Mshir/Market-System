import { afterEach, describe, expect, it } from "vitest";
import { dropManualSaleKey, manualSaleKey, parkManualSale, pendingManualSale } from "../features/manual-sales/manualSaleKey";
import {
  cashMovementKey,
  clearCashMovementKey,
  clearNoSaleKey,
  markCashMovementUnknown,
  markNoSaleUnknown,
  noSaleKey,
} from "../features/till/drawerKeys";
import { clearPriceListKey, markPriceListUnknown, priceListKey } from "../features/price-lists/priceListKey";
import { paymentKey } from "../features/till/paymentKey";
import { clearReturnKey, markReturnUnknown, returnKey } from "../features/till/returnKey";
import { adjustKeys } from "../features/customers/adjustKey";
import { stockAdjustKeys } from "../features/stock/stockAdjustKey";
import { cardAdjustKeys } from "../features/stored-value/cardAdjustKey";
import { clearSessionKeys } from "./clearKeys";

afterEach(() => {
  clearReturnKey();
  clearCashMovementKey();
  clearNoSaleKey();
  dropManualSaleKey();
  clearPriceListKey();
  for (const keys of [adjustKeys, stockAdjustKeys, cardAdjustKeys]) keys.clear();
});

describe("clearSessionKeys (M13)", () => {
  it("forgets every settled key, so the next user starts clean", () => {
    const before = {
      pay: paymentKey("b1"), ret: returnKey("sig"), cash: cashMovementKey("c"), noSale: noSaleKey("n"), manual: manualSaleKey(),
    };
    const list = priceListKey("csv");
    clearSessionKeys();
    expect(priceListKey("csv")).not.toBe(list);
    expect(paymentKey("b1")).not.toBe(before.pay);
    expect(returnKey("sig")).not.toBe(before.ret);
    expect(cashMovementKey("c")).not.toBe(before.cash);
    expect(noSaleKey("n")).not.toBe(before.noSale);
    expect(manualSaleKey()).not.toBe(before.manual);
  });

  it("keeps a key whose outcome is unknown, so the same entry typed again cannot be recorded twice", () => {
    const ret = returnKey("sig");
    markReturnUnknown();
    const cash = cashMovementKey("c");
    markCashMovementUnknown();
    const noSale = noSaleKey("n");
    markNoSaleUnknown();
    const manual = manualSaleKey();
    parkManualSale({ idempotency_key: manual } as never);
    const list = priceListKey("csv");
    markPriceListUnknown("csv", list);
    clearSessionKeys();
    expect(priceListKey("csv")).toBe(list);
    expect(returnKey("sig")).toBe(ret);
    expect(cashMovementKey("c")).toBe(cash);
    expect(noSaleKey("n")).toBe(noSale);
    expect(manualSaleKey()).toBe(manual);
    expect(pendingManualSale()).not.toBeNull();
  });

  it("drops a kept key once its request is settled", () => {
    const cash = cashMovementKey("c");
    markCashMovementUnknown();
    clearCashMovementKey(); // success or a definite refusal
    expect(cashMovementKey("c")).not.toBe(cash);
  });

  it.each([
    ["points", adjustKeys],
    ["stock", stockAdjustKeys],
    ["card balance", cardAdjustKeys],
  ])("keeps the keys of %s adjustments that are unanswered or being sent, and only those", (_, keys) => {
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
});
