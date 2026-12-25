import { describe, expect, it } from "vitest";
import { formatMajor, formatMoney, formatQuantity, parseMoney } from "./format";

describe("formatMoney", () => {
  it("formats exponent 2", () => {
    expect(formatMoney(1250, 2, "USD", "en-US")).toBe("$12.50");
    expect(formatMoney(5, 2, "USD", "en-US")).toBe("$0.05");
  });
  it("formats exponent 0 without a decimal separator", () => {
    const s = formatMoney(1500, 0, "IQD", "en");
    expect(s).toContain("1,500");
    expect(s).not.toContain(".");
  });
  it("formats exponent 3 (KWD)", () => {
    expect(formatMoney(12345, 3, "KWD", "en-US")).toContain("12.345");
    expect(formatMoney(5, 3, "KWD", "en-US")).toContain("0.005");
  });
  it("handles negatives and zero", () => {
    expect(formatMoney(-1250, 2, "USD", "en-US")).toBe("-$12.50");
    expect(formatMoney(0, 2, "USD", "en-US")).toBe("$0.00");
  });
  it("is exact for the largest safe integers", () => {
    expect(formatMoney(Number.MAX_SAFE_INTEGER, 2, "USD", "en-US")).toBe("$90,071,992,547,409.91");
    expect(formatMoney(Number.MAX_SAFE_INTEGER, 0, "IQD", "en-US")).toContain("9,007,199,254,740,991");
  });
  it("uses the locale's digits and separators", () => {
    expect(formatMoney(123456, 2, "USD", "de-DE")).toContain("1.234,56");
  });
  it("rejects non-integer minor units", () => {
    expect(() => formatMoney(12.5, 2, "USD", "en")).toThrow();
  });
});

describe("formatQuantity", () => {
  it("shows weight in kg with 3 decimals", () => {
    expect(formatQuantity(1.5, "weight", "en-US")).toBe("1.500 kg");
    expect(formatQuantity(1.5, "weight", "de-DE")).toBe("1,500 kg");
    expect(formatQuantity(1.5, "weight", "ar-EG")).toMatch(/١[٫.]٥٠٠/);
  });
  it("shows each as a whole number", () => {
    expect(formatQuantity(12, "each", "en-US")).toBe("12");
  });
});

describe("parseMoney", () => {
  it("converts major units to minor units through the exponent", () => {
    expect(parseMoney("0.25", 2)).toBe(25);
    expect(parseMoney("12", 2)).toBe(1200);
    expect(parseMoney("12.5", 2)).toBe(1250);
    expect(parseMoney("250", 0)).toBe(250);
    expect(parseMoney("٢٫٥", 2)).toBe(250);
    expect(parseMoney("۲۵", 2)).toBe(2500);
    expect(parseMoney(" 1.250 ", 3)).toBe(1250);
  });
  it("rejects anything it cannot read exactly", () => {
    for (const bad of ["", "abc", "-1", "1,5", "0.255", "1.5", "1e3", "٢,٥", ".5", "1."]) {
      expect(parseMoney(bad, bad === "1.5" ? 0 : 2), bad).toBeNull();
    }
    expect(parseMoney("9007199254740992", 0)).toBeNull();
  });
});

describe("formatMajor", () => {
  it("round-trips with parseMoney", () => {
    expect(formatMajor(25, 2)).toBe("0.25");
    expect(formatMajor(100, 2)).toBe("1.00");
    expect(formatMajor(250, 0)).toBe("250");
    expect(formatMajor(5, 3)).toBe("0.005");
    for (const [m, e] of [[0, 2], [123456, 2], [7, 0], [1250, 3]] as const) {
      expect(parseMoney(formatMajor(m, e), e)).toBe(m);
    }
  });
});
