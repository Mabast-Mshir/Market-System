import { describe, expect, it } from "vitest";
import en from "../../i18n/locales/en.json";
import ar from "../../i18n/locales/ar.json";

// Arabic has more plural forms than English: compare keys without the _zero/_one/... suffix.
function keys(o: unknown, prefix = ""): string[] {
  if (typeof o !== "object" || o === null) return [prefix];
  return Object.entries(o).flatMap(([k, v]) => keys(v, prefix ? `${prefix}.${k}` : k));
}
const base = (k: string) => k.replace(/_(zero|one|two|few|many|other)$/, "");

describe("till.sell translations", () => {
  it("en and ar have the same keys", () => {
    const e = new Set(keys(en.till.sell).map(base));
    const a = new Set(keys(ar.till.sell).map(base));
    expect([...e].filter((k) => !a.has(k))).toEqual([]);
    expect([...a].filter((k) => !e.has(k))).toEqual([]);
  });
  it("Arabic Cancel is not the word for void", () => {
    expect(ar.till.sell.cancel).toBe("رجوع");
    expect(ar.till.sell.cancel).not.toBe(ar.till.sell.voidBasket.submit);
  });
});
