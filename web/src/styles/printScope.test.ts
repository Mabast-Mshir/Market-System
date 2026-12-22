import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

function cssFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n);
    return statSync(p).isDirectory() ? cssFiles(p) : p.endsWith(".css") ? [p] : [];
  });
}
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, "");

/** The text between the braces opened at `from` (just after the "{"). */
function block(s: string, from: number): string {
  let depth = 1;
  let i = from;
  for (; i < s.length && depth > 0; i++) depth += s[i] === "{" ? 1 : s[i] === "}" ? -1 : 0;
  return s.slice(from, i - 1);
}

/** Selectors of every rule directly inside a @media print block (also nested @page names). */
function printSelectors(css: string): string[] {
  const out: string[] = [];
  for (const m of css.matchAll(/@media[^{]*\bprint\b[^{]*\{/g)) {
    const body = block(css, m.index! + m[0].length);
    for (const r of body.matchAll(/([^{}]+)\{/g)) {
      if (r[1].trim().startsWith("@")) continue;
      out.push(...r[1].split(",").map((x) => x.trim()));
    }
  }
  return out;
}

/**
 * A valid CSS page `size`: `auto`, a page-size keyword with an optional orientation, or one or
 * two lengths. Anything else (for example "80mm auto") is an invalid declaration that the
 * browser drops, so the printout silently falls back to the printer's default paper.
 */
const LENGTH = /^\d+(\.\d+)?(mm|cm|in|pt|px)$/;
const PAGE_KEYWORDS = /^(a[345]|b[45]|jis-b[45]|letter|legal|ledger)$/i;
function validPageSize(value: string): boolean {
  const parts = value.trim().split(/\s+/);
  if (parts.length === 1 && /^(auto|portrait|landscape)$/.test(parts[0])) return true;
  if (parts.every((p) => LENGTH.test(p))) return parts.length <= 2;
  const orient = parts.filter((p) => /^(portrait|landscape)$/.test(p));
  const named = parts.filter((p) => PAGE_KEYWORDS.test(p));
  return named.length === 1 && orient.length <= 1 && named.length + orient.length === parts.length;
}

const files = cssFiles("src").map((p) => [p, strip(readFileSync(p, "utf8"))] as const);

describe("validPageSize", () => {
  it("accepts lengths, keywords and auto", () => {
    for (const v of ["80mm 297mm", "80mm", "A4", "A4 landscape", "auto", "210mm 297mm"]) expect(validPageSize(v), v).toBe(true);
  });
  it("refuses what a browser drops", () => {
    for (const v of ["80mm auto", "auto 80mm", "80mm 297mm 10mm", "A4 A5", "wide"]) expect(validPageSize(v), v).toBe(false);
  });
});

describe("print rules are scoped", () => {
  it("there are css files to check", () => expect(files.length).toBeGreaterThan(2));
  for (const [path, css] of files) {
    it(`${path}: every @media print selector sits under body.printing-*`, () => {
      for (const sel of printSelectors(css)) expect(sel, sel).toMatch(/^body\.printing-[a-z0-9-]+/);
    });
    it(`${path}: every @page size is valid CSS`, () => {
      for (const m of css.matchAll(/@page[^{]*\{([^}]*)\}/g)) {
        for (const d of m[1].matchAll(/(?:^|;)\s*size\s*:\s*([^;]+)/g)) expect(validPageSize(d[1]), `${m[0]}`).toBe(true);
      }
    });
    it(`${path}: every @page is named`, () => {
      for (const m of css.matchAll(/@page([^{]*)\{/g)) expect(m[1].trim(), m[0]).toMatch(/^[a-z][\w-]*$/i);
    });
  }
});
