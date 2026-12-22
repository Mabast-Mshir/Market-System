import { describe, expect, it } from "vitest";
import { cashDue, looksLikeCardNumber, quickAmounts } from "./payRules";

describe("looksLikeCardNumber", () => {
  it.each([
    "4539148803436467",
    "4539 1488 0343 6467",
    "4539-1488-0343-6467",
    "4539.1488.0343.6467",
    "4539/1488/0343/6467",
    "ref 4539 1488 0343 6467 ok",
    "4539 - 1488 / 0343 . 6467",
    "4539148803436468", // any 13-19 digit stretch that passes Luhn counts, as on the server
    "12345678901234567890123",
  ])("catches %s", (text) => expect(looksLikeCardNumber(text)).toBe(true));
  it.each(["AUTH-77", "1234567890123", "123456789012", "TERM 12 BATCH 345", "", "20261221093000", "1111111111111111"])("lets %s through", (text) =>
    expect(looksLikeCardNumber(text)).toBe(false),
  );
});

describe("cash", () => {
  it("rounds what is due to the cash increment, halves up", () => {
    expect(cashDue(1002, 5)).toBe(1000);
    expect(cashDue(1003, 5)).toBe(1005);
    expect(cashDue(1004, 5)).toBe(1005);
    expect(cashDue(1000, 1)).toBe(1000);
    expect(cashDue(0, 5)).toBe(0);
  });
  it("offers exact then the next round amounts from the denominations", () => {
    expect(quickAmounts(250, [10000, 1000, 500, 100], 5)).toEqual([250, 300, 500, 1000, 10000]);
    expect(quickAmounts(1000, [1000, 500], 5)).toEqual([1000, 1500, 2000]);
    expect(quickAmounts(0, [1000], 5)).toEqual([]);
  });
});
