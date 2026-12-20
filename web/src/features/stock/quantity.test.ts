import { describe, expect, it } from "vitest";
import { parseQuantity } from "./quantity";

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
