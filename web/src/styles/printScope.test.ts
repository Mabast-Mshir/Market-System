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

const files = cssFiles("src").map((p) => [p, strip(readFileSync(p, "utf8"))] as const);

describe("print rules are scoped", () => {
  it("there are css files to check", () => expect(files.length).toBeGreaterThan(2));
  for (const [path, css] of files) {
    it(`${path}: every @media print selector sits under body.printing-*`, () => {
      for (const sel of printSelectors(css)) expect(sel, sel).toMatch(/^body\.printing-[a-z0-9-]+/);
    });
    it(`${path}: every @page is named`, () => {
      for (const m of css.matchAll(/@page([^{]*)\{/g)) expect(m[1].trim(), m[0]).toMatch(/^[a-z][\w-]*$/i);
    });
  }
});
