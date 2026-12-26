import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync("src/features/purchasing/orderSheet.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const print = /@media print\s*\{((?:[^{}]|\{[^{}]*\})*)\}/.exec(css)?.[1] ?? "";
const selectors = [...print.matchAll(/([^{}]+)\{/g)].flatMap((m) => m[1].split(",").map((s) => s.trim()));

describe("order print rules", () => {
  it("every print rule sits under its own body class", () => {
    expect(selectors.length).toBeGreaterThan(0);
    for (const s of selectors) expect(s).toMatch(/^body\.printing-order\b/);
  });
  it("prints on a named A4 page, and not at all on screen", () => {
    expect(css).toMatch(/@page order\s*\{\s*size:\s*A4;/);
    expect(print).toMatch(/body\.printing-order > #order-print-root\s*\{[^}]*page:\s*order/);
    expect(css.replace(print, "")).toMatch(/#order-print-root\s*\{\s*display:\s*none;?\s*\}/);
  });
  it("repeats the head of the table and never splits a line", () => {
    expect(print).toMatch(/thead\s*\{[^}]*display:\s*table-header-group/);
    expect(print).toMatch(/\btr\s*\{[^}]*break-inside:\s*avoid/);
  });
});
