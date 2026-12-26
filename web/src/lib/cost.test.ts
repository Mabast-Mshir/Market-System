import { describe, expect, it } from "vitest";
import { initI18n } from "../i18n";
import { formatUnitCost, unitCostMicro } from "./cost";

const USD = { currency_code: "USD", currency_exponent: 2 };

describe("unitCostMicro", () => {
  it.each([
    [1050, 12, 87_500_000],
    [1000, 24, 41_666_667],
    [1, 2_000_000 / 2, 1],
    [1, 3, 333_333],
    [5, 1_000_000, 5],
    [0, 7, 0],
    [10 ** 12, 1_000_000, 10 ** 12],
  ])("%i minor for %i units is %i", (cost, size, micro) => expect(unitCostMicro(cost, size)).toBe(micro));

  it("rounds halves up, exactly", () => {
    // 1 × 1,000,000 / 64 = 15,625; / 128 = 7,812.5
    expect(unitCostMicro(1, 64)).toBe(15_625);
    expect(unitCostMicro(1, 128)).toBe(7_813);
  });
});

describe("formatUnitCost", () => {
  it("shows two more decimals only when they say something", () => {
    expect(formatUnitCost(unitCostMicro(1000, 24), "each", USD, "en")).toBe("$0.4167");
    expect(formatUnitCost(unitCostMicro(1200, 24), "each", USD, "en")).toBe("$0.50");
  });
  it("never shows a tiny cost as nothing", async () => {
    await initI18n("en");
    expect(formatUnitCost(1, "each", USD, "en")).toBe("less than $0.0001");
    expect(formatUnitCost(4_999, "each", USD, "en")).toBe("less than $0.0001");
    expect(formatUnitCost(5_000, "each", USD, "en")).toBe("$0.0001");
    expect(formatUnitCost(0, "each", USD, "en")).toBe("$0.00");
  });
  it("is per kilogram for weighed goods", () => {
    expect(formatUnitCost(unitCostMicro(2500, 10_000), "weight", USD, "en")).toBe("$2.50");
  });
  it("follows a currency without decimals", () => {
    const iqd = { currency_code: "IQD", currency_exponent: 0 };
    expect(formatUnitCost(unitCostMicro(1250, 24), "each", iqd, "en")).toMatch(/52\.08/);
    expect(formatUnitCost(unitCostMicro(12_000, 24), "each", iqd, "en")).toMatch(/500$/);
  });
});
