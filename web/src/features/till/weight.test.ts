import { describe, expect, it } from "vitest";
import { parseKgToGrams } from "./weight";

describe("parseKgToGrams", () => {
  it("converts with integer maths", () => {
    expect(parseKgToGrams("1.25")).toBe(1250);
    expect(parseKgToGrams("0.005")).toBe(5);
    expect(parseKgToGrams("2")).toBe(2000);
    expect(parseKgToGrams("٢٫٥")).toBe(2500);
    expect(parseKgToGrams(" 0.1 ")).toBe(100);
    expect(parseKgToGrams("100")).toBe(100_000);
    expect(parseKgToGrams("0.001")).toBe(1);
    expect(parseKgToGrams("1.005")).toBe(1005);
    expect(parseKgToGrams("19.999")).toBe(19_999);
  });
  it("rejects what cannot be sent", () => {
    for (const bad of ["", "0", "0.000", "1.2345", "100.001", "101", "-1", "1,5", "abc", "1e3", ".5", "1.", "٣٫"]) {
      expect(parseKgToGrams(bad), bad).toBeNull();
    }
  });
});
