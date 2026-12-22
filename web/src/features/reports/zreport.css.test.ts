import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync("src/features/reports/zreport.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const print = /@media print\s*\{((?:[^{}]|\{[^{}]*\})*)\}/.exec(css)?.[1] ?? "";
const rule = (selector: RegExp) =>
  [...print.matchAll(/([^{}]+)\{([^}]*)\}/g)].filter((m) => selector.test(m[1])).map((m) => m[2]).join(";");

describe("Z report print rules", () => {
  for (const mode of ["a4", "slip"]) {
    const body = `body\\.printing-zreport-${mode}`;
    it(`${mode}: everything but the report and the boxes holding it is left out (banners, nav, header)`, () => {
      expect(rule(new RegExp(`${body} \\*:not\\(:has\\(\\.zreport\\)\\):not\\(\\.zreport\\):not\\(\\.zreport \\*\\)`))).toMatch(/display:\s*none/);
    });
    it(`${mode}: the shell grid is reset, so no 12rem navigation column is kept`, () => {
      expect(rule(new RegExp(`${body} :has\\(\\.zreport\\)`))).toMatch(/display:\s*block/);
    });
    it(`${mode}: the report takes its named page`, () => {
      expect(rule(new RegExp(`${body} \\.zreport\\s*$`))).toMatch(new RegExp(`page:\\s*zreport-${mode}`));
    });
  }
  it("names no class the app does not render", () => {
    expect(print).not.toMatch(/\.ops-banner/);
  });
});
