import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { expect, it } from "vitest";

const physical =
  /(margin|padding)-(left|right)|(?<![-\w])(left|right)\s*:|text-align:\s*(left|right)|float:\s*(left|right)|border-(left|right)|(?<![-\w])(border-top-left|border-top-right|border-bottom-left|border-bottom-right)-radius/;

function cssFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? cssFiles(p) : p.endsWith(".css") ? [p] : [];
  });
}

it("CSS uses logical properties only", () => {
  const files = cssFiles("src");
  expect(files.length).toBeGreaterThan(0);
  for (const f of files) {
    const css = readFileSync(f, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
    expect(css, f).not.toMatch(physical);
  }
});
