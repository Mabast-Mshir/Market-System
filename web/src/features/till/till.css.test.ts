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
  it("prints the slip in normal flow, so its named 80 mm page applies", () => {
    const print = /@media print\s*\{((?:[^{}]|\{[^{}]*\})*)\}/.exec(css)?.[1] ?? "";
    const slip = /body\.printing-shift-slip \.till-slip\s*\{([^}]*)\}/.exec(print)?.[1] ?? "";
    expect(slip).toMatch(/page:\s*shift-slip/);
    expect(slip).not.toMatch(/position:\s*(absolute|fixed)/);
    expect(print).toMatch(/body\.printing-shift-slip \*:not\(:has\(\.till-slip\)\):not\(\.till-slip\):not\(\.till-slip \*\)\s*\{\s*display:\s*none/);
  });
  it("no text under 18px (1.125rem) on screen; the print slip is exempt", () => {
    const screenCss = css.replace(/@media print\s*\{(?:[^{}]|\{[^{}]*\})*\}/g, "");
    const sizes = [...screenCss.matchAll(/font-size:\s*([^;}]+)/g)].map((m) => m[1].trim());
    expect(sizes.length).toBeGreaterThan(0);
    for (const v of sizes) {
      if (v === "inherit") continue;
      const m = /^([0-9.]+)(rem|px)$/.exec(v);
      expect(m, `unsupported font-size ${v}`).not.toBeNull();
      expect(Number(m![1]) * (m![2] === "rem" ? 16 : 1), v).toBeGreaterThanOrEqual(18);
    }
    expect(screenCss).toMatch(/\.till,[^{]*\{\s*font-size:\s*1\.125rem/);
  });
});
