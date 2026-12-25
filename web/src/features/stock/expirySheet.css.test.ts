import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync("src/features/stock/expirySheet.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const print = /@media print\s*\{((?:[^{}]|\{[^{}]*\})*)\}/.exec(css)?.[1] ?? "";

// That every print rule is scoped is checked for all files in styles/printScope.test.ts.
describe("the printed expiry list", () => {
  it("prints on a named A4 page, and not at all on screen", () => {
    expect(css).toMatch(/@page expiry\s*\{\s*size:\s*A4;/);
    expect(print).toMatch(/body\.printing-expiry > #expiry-print-root\s*\{[^}]*page:\s*expiry/);
    expect(css.replace(print, "")).toMatch(/#expiry-print-root\s*\{\s*display:\s*none;?\s*\}/);
  });
  it("repeats the head of the table and never splits a line", () => {
    expect(print).toMatch(/thead\s*\{[^}]*display:\s*table-header-group/);
    expect(print).toMatch(/\btr\s*\{[^}]*break-inside:\s*avoid/);
  });
});
