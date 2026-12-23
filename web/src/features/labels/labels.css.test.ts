import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync("src/features/labels/labels.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const print = /@media print\s*\{((?:[^{}]|\{[^{}]*\})*)\}/.exec(css)?.[1] ?? "";
const selectors = [...print.matchAll(/([^{}]+)\{/g)].flatMap((m) => m[1].split(",").map((s) => s.trim()));

describe("label print rules", () => {
  it("every print rule sits under its own body class", () => {
    expect(selectors.length).toBeGreaterThan(0);
    for (const s of selectors) expect(s).toMatch(/^body\.printing-(labels|stickers)\b/);
  });
  it("shelf labels print on a named A4 page with no margin", () => {
    expect(css).toMatch(/@page labels\s*\{\s*size:\s*A4;\s*margin:\s*0\s*\}/);
    expect(print).toMatch(/body\.printing-labels > #labels-print-root\s*\{[^}]*page:\s*labels/);
  });
  it("each sticker size has its own named page", () => {
    for (const [page, size, cls] of [["stickers", "58mm 40mm", "58x40"], ["stickers-50x30", "50mm 30mm", "50x30"], ["stickers-40x30", "40mm 30mm", "40x30"]]) {
      expect(css).toMatch(new RegExp(`@page ${page}\\s*\\{\\s*size:\\s*${size};\\s*margin:\\s*0\\s*\\}`));
      expect(print).toMatch(new RegExp(`body\\.printing-stickers \\.sticker--${cls}\\s*\\{[^}]*page:\\s*${page}\\s*[;}]`));
    }
  });
});
