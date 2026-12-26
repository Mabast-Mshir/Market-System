import i18next from "i18next";
import { beforeAll, describe, expect, it } from "vitest";
import { initI18n } from "../../i18n";
import { reasonText } from "./reason";
import { suggestion } from "./testData";

beforeAll(() => initI18n("en"));
const say = (over: Parameters<typeof suggestion>[0], lang = "en") => reasonText(suggestion(over), i18next.getFixedT(lang), lang);

describe("reasonText", () => {
  it.each([
    [{}, "12 left, 24 on order, sells about 6 a day"],
    [{ on_order: 0, balance: 0 }, "none left, sells about 6 a day"],
    [{ on_order: 0, balance: -3 }, "stock is 3 below zero (count it), sells about 6 a day"],
    [{ on_order: 0, sold: 40 }, "12 left, sells about 1.4 a day"],
    [{ on_order: 0, sold: 9 }, "12 left, sold 9 in the last 28 days"],
    [{ on_order: 0, sold: 0 }, "12 left, none sold in the last 28 days"],
    [{ on_order: 0, sold: 0, sales_days: 0 }, "12 left, no sales figures yet"],
    [{ on_order: 0, sold: 18, sales_days: 3 }, "12 left, sells about 6 a day, from only 3 days of sales"],
    [{ on_order: 0, sold: 2, sales_days: 1 }, "12 left, sells about 2 a day, from only 1 day of sales"],
    [{ unit_type: "weight", balance: 2500, on_order: 5000, sold: 42_000 }, "2.500 kg left, 5.000 kg on order, sells about 1.5 kg a day"],
    [{ unit_type: "weight", balance: 0, on_order: 0, sold: 700 }, "none left, sold 0.700 kg in the last 28 days"],
  ] as const)("%j", (over, text) => expect(say(over)).toBe(text));

  it("speaks Arabic, with its plural forms", () => {
    const text = say({ on_order: 0, sold: 3, sales_days: 3 }, "ar");
    expect(text).toMatch(/أيام فقط$/);
    expect(text).not.toMatch(/[a-z{}]/i);
  });
});
