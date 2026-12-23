import { describe, expect, it } from "vitest";
import { paginate, SHEETS } from "./sheets";

const items = Array.from({ length: 24 }, (_, i) => i + 1);

describe("sheet presets", () => {
  it("fit on A4 (210 x 297 mm)", () => {
    for (const s of Object.values(SHEETS)) {
      expect(s.marginLeft + s.columns * s.width + (s.columns - 1) * s.columnGap).toBeLessThanOrEqual(210);
      expect(s.marginTop + s.rows * s.height).toBeLessThanOrEqual(297);
    }
  });
});

describe("paginate", () => {
  it("starts at label 5 on a part-used 3 x 8 sheet and runs onto a second page", () => {
    const pages = paginate(items, SHEETS.a4_3x8, 5);
    expect(pages).toHaveLength(2);
    expect(pages[0]).toHaveLength(24);
    expect(pages[0].slice(0, 4)).toEqual([null, null, null, null]);
    expect(pages[0][4]).toBe(1);
    expect(pages[0][23]).toBe(20);
    expect(pages[1]).toEqual([21, 22, 23, 24]);
  });
});
