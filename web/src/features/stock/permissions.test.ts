import { describe, expect, it } from "vitest";
import { adjustableTypes } from "./permissions";

describe("adjustableTypes", () => {
  it("gives a stock clerk nothing: waste has its own page", () => {
    expect(adjustableTypes((p) => ["stock.view", "stock.record_waste"].includes(p))).toEqual([]);
  });
  it("gives stock.adjust the rest", () => {
    expect(adjustableTypes((p) => p === "stock.adjust")).toEqual(["unknown_loss", "count_correction", "opening_balance"]);
  });
  it("gives nothing without a permission", () => {
    expect(adjustableTypes(() => false)).toEqual([]);
  });
});
