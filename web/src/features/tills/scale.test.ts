import { describe, expect, it } from "vitest";
import { gtinCheckDigit, parseLayouts, readScaleBarcode, type ScaleLayout } from "./scale";

// Mirrors api/tests/test_scale.py
const WEIGHT: ScaleLayout = { pattern: "21IIIIIVVVVVC", value_kind: "weight_g", value_scale: 1 };
const PRICE: ScaleLayout = { pattern: "22IIIIXVVVVVC", value_kind: "price_minor", value_scale: 1 };
const ean = (body12: string) => body12 + gtinCheckDigit(body12);

describe("readScaleBarcode", () => {
  it("reads a weight label", () => {
    expect(readScaleBarcode(ean("210012301255"), [WEIGHT, PRICE])).toEqual({
      ok: true, item_code: "123", value_kind: "weight_g", value: 1255,
    });
  });
  it("reads a price label, also in its zero-padded 14-digit form", () => {
    expect(readScaleBarcode("0" + ean("220123904500"), [WEIGHT, PRICE])).toEqual({
      ok: true, item_code: "123", value_kind: "price_minor", value: 4500,
    });
  });
  it("says no match for other prefixes and non-numeric input", () => {
    for (const code of ["5901234123457", "abc", "12345", ""]) {
      expect(readScaleBarcode(code, [WEIGHT])).toEqual({ ok: false, reason: "no_match" });
    }
  });
  it("reports a bad check digit", () => {
    expect(readScaleBarcode("2100123012550", [WEIGHT])).toEqual({ ok: false, reason: "check_digit" });
  });
  it("applies value_scale and an all-zero item code", () => {
    const layout = { ...WEIGHT, value_scale: 10 };
    expect(readScaleBarcode(ean("210000000125"), [layout])).toEqual({
      ok: true, item_code: "0", value_kind: "weight_g", value: 1250,
    });
  });
});

describe("parseLayouts", () => {
  it("rejects invalid layouts", () => {
    for (const bad of ["19IIIIIVVVVVC", "21IIIIIVVVVV", "21IVIVIVVVVVC", "21IIIIIIIVVVC"]) {
      expect(() => parseLayouts([{ pattern: bad, value_kind: "weight_g" }]), bad).toThrow("layout_invalid");
    }
    for (const bad of [
      { pattern: "21IIIIIVVVVVC", value_kind: "bogus" },
      { pattern: "21IIIIIVVVVVC", value_kind: "weight_g", value_scale: 0 },
      { pattern: "21IIIIIVVVVVC", value_kind: "weight_g", value_scale: 1.5 },
      { pattern: "21IIIIIVVVVVC", value_kind: "weight_g", value_scale: "10" },
      { value_kind: "weight_g" },
      null,
    ]) {
      expect(() => parseLayouts([bad as never])).toThrow("layout_invalid");
    }
  });
  it("rejects two layouts sharing a prefix", () => {
    expect(() =>
      parseLayouts([
        { pattern: "21IIIIIVVVVVC", value_kind: "weight_g" },
        { pattern: "21IIIIXVVVVVC", value_kind: "price_minor" },
      ]),
    ).toThrow("layout_overlap");
  });
  it("accepts a valid layout and defaults the scale to 1", () => {
    expect(parseLayouts([{ pattern: "22IIIIXVVVVVC", value_kind: "price_minor", value_scale: 10 }])).toEqual([
      { pattern: "22IIIIXVVVVVC", value_kind: "price_minor", value_scale: 10 },
    ]);
    expect(parseLayouts([{ pattern: "21IIIIIVVVVVC", value_kind: "weight_g" }])[0].value_scale).toBe(1);
  });
});
