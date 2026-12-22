import { describe, expect, it } from "vitest";
import { dropManualSaleKey, manualSaleKey, parkManualSale, pendingManualSale } from "../features/manual-sales/manualSaleKey";
import { cashMovementKey, noSaleKey } from "../features/till/drawerKeys";
import { paymentKey } from "../features/till/paymentKey";
import { returnKey } from "../features/till/returnKey";
import { clearSessionKeys } from "./clearKeys";

describe("clearSessionKeys (M13)", () => {
  it("forgets every idempotency key and the parked manual sale, so the next user starts clean", () => {
    const before = {
      pay: paymentKey("b1"), ret: returnKey("sig"), cash: cashMovementKey("c"), noSale: noSaleKey("n"), manual: manualSaleKey(),
    };
    parkManualSale({ idempotency_key: before.manual } as never);
    clearSessionKeys();
    expect(pendingManualSale()).toBeNull();
    expect(paymentKey("b1")).not.toBe(before.pay);
    expect(returnKey("sig")).not.toBe(before.ret);
    expect(cashMovementKey("c")).not.toBe(before.cash);
    expect(noSaleKey("n")).not.toBe(before.noSale);
    expect(manualSaleKey()).not.toBe(before.manual);
    dropManualSaleKey();
  });
});
