import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync("src/features/till/till.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");

describe("till layout", () => {
  it("till layout uses logical properties", () => {
    expect(css).not.toMatch(/(?<![-\w])(left|right)(?![-\w])/);
    expect(css).not.toMatch(/-(left|right)\b/);
    expect(css).toMatch(/inline-size/);
    expect(css).toMatch(/padding-inline|margin-inline|inset-inline/);
  });
  it("has a print-only 80 mm shift slip", () => {
    expect(css).toMatch(/@media print/);
    expect(css).toMatch(/80mm/);
    expect(css).toMatch(/\.till-slip/);
  });
});
