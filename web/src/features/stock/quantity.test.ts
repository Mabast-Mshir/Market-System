import { describe, expect, it } from "vitest";
import { baseUnitsText, parseBaseUnits, parseQuantity } from "./quantity";

describe("parseQuantity", () => {
  it("converts kg strings to grams without float maths", () => {
    expect(parseQuantity("1.25", "weight", "damaged")).toEqual({ ok: true, delta: -1250 });
    expect(parseQuantity("0.001", "weight", "damaged")).toEqual({ ok: true, delta: -1 });
    expect(parseQuantity("1.1", "weight", "received")).toEqual({ ok: true, delta: 1100 });
    expect(parseQuantity("2", "weight", "expired")).toEqual({ ok: true, delta: -2000 });
    expect(parseQuantity("4.35", "weight", "received")).toEqual({ ok: true, delta: 4350 }); // 4.35*1000 !== 4350 in floats
  });
  it("rejects more than 3 fraction digits and non-numbers", () => {
    expect(parseQuantity("1.2345", "weight", "damaged")).toEqual({ ok: false, error: "decimals" });
    expect(parseQuantity("abc", "weight", "damaged")).toEqual({ ok: false, error: "invalid" });
    expect(parseQuantity("1e3", "weight", "damaged")).toEqual({ ok: false, error: "invalid" });
    expect(parseQuantity("", "each", "damaged")).toEqual({ ok: false, error: "invalid" });
    expect(parseQuantity("-1", "each", "damaged")).toEqual({ ok: false, error: "signFixed" });
  });
  it("accepts Arabic-Indic and Persian digits and the Arabic decimal separator", () => {
    expect(parseQuantity("١٫٢٥", "weight", "received")).toEqual({ ok: true, delta: 1250 });
    expect(parseQuantity("۳", "each", "received")).toEqual({ ok: true, delta: 3 });
    expect(parseQuantity("١٫٢٣٤٥", "weight", "received")).toEqual({ ok: false, error: "decimals" });
  });
  it("counts pieces as whole numbers", () => {
    expect(parseQuantity("3", "each", "damaged")).toEqual({ ok: true, delta: -3 });
    expect(parseQuantity("1.5", "each", "damaged")).toEqual({ ok: false, error: "decimals" });
  });
  it("rejects zero and quantities beyond the API limit", () => {
    expect(parseQuantity("0", "each", "damaged")).toEqual({ ok: false, error: "zero" });
    expect(parseQuantity("0.000", "weight", "damaged")).toEqual({ ok: false, error: "zero" });
    expect(parseQuantity("1000000000000", "each", "received")).toEqual({ ok: true, delta: 10 ** 12 });
    expect(parseQuantity("1000000000001", "each", "received")).toEqual({ ok: false, error: "tooLarge" });
    expect(parseQuantity("999999999999999999999", "each", "received")).toEqual({ ok: false, error: "tooLarge" });
  });
  it("lets only a count correction be signed", () => {
    expect(parseQuantity("-2", "each", "count_correction")).toEqual({ ok: true, delta: -2 });
    expect(parseQuantity("2", "each", "count_correction")).toEqual({ ok: true, delta: 2 });
    expect(parseQuantity("-1.5", "weight", "count_correction")).toEqual({ ok: true, delta: -1500 });
  });
});

describe("base units", () => {
  it.each([
    ["24", "each", 24], ["0", "each", 0], ["٢٤", "each", 24], ["1.5", "each", null], ["-3", "each", null],
    ["10", "weight", 10_000], ["0.5", "weight", 500], ["٠٫٢٥", "weight", 250], ["0.0005", "weight", null],
    ["", "weight", null], ["1.", "weight", null], ["99999999999999999999", "each", null],
  ] as const)("%s (%s) is %s", (text, unit, units) => expect(parseBaseUnits(text, unit)).toBe(units));

  it.each([[10_000, "10"], [500, "0.5"], [1250, "1.25"], [0, "0"], [100_000, "100"]])("%i g is typed %s", (units, text) => {
    expect(baseUnitsText(units, "weight")).toBe(text);
    expect(parseBaseUnits(text, "weight")).toBe(units);
  });
  it("pieces keep their zeros", () => expect(baseUnitsText(100, "each")).toBe("100"));
});
