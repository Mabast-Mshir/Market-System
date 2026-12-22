import { describe, expect, it } from "vitest";
import ar from "../../i18n/locales/ar.json";
import en from "../../i18n/locales/en.json";

function keys(o: unknown, prefix = ""): string[] {
  if (typeof o !== "object" || o === null) return [prefix];
  return Object.entries(o).flatMap(([k, v]) => keys(v, prefix ? `${prefix}.${k}` : k));
}
const base = (k: string) => k.replace(/_(zero|one|two|few|many|other)$/, "");

describe("checkout translations", () => {
  for (const group of ["pay", "returns", "noSale", "receipt"] as const) {
    it(`till.${group} has the same keys in en and ar`, () => {
      const t = (l: { till: unknown }) => (l.till as Record<string, unknown>)[group];
      expect(t(en)).toBeDefined();
      const e = new Set(keys(t(en)).map(base));
      const a = new Set(keys(t(ar)).map(base));
      expect([...e].filter((k) => !a.has(k))).toEqual([]);
      expect([...a].filter((k) => !e.has(k))).toEqual([]);
    });
  }
});
