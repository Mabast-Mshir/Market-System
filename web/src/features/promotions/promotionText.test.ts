import i18next from "i18next";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { initI18n } from "../../i18n";
import { promotionName, promotionText, type PromotionSummary } from "./promotionText";

const money = (minor: number) => (minor / 100).toFixed(2);
const summary = (over: Partial<PromotionSummary>): PromotionSummary => ({
  kind: "percent_off", x: null, y: null, percent_bp: null, amount_minor: null,
  price_minor: null, min_spend_minor: null, ...over,
});
const text = (over: Partial<PromotionSummary>) => promotionText(summary(over), i18next.t, money);

describe("promotionText (en)", () => {
  beforeAll(() => initI18n("en"));

  it.each([
    [{ kind: "percent_off", percent_bp: 1000 }, "10% off"],
    [{ kind: "percent_off", percent_bp: 1250 }, "12.5% off"],
    [{ kind: "amount_off", amount_minor: 150 }, "1.50 off"],
    [{ kind: "fixed_price", price_minor: 999 }, "Only 9.99"],
    [{ kind: "x_for_price", x: 3, price_minor: 500 }, "3 for 5.00"],
    [{ kind: "buy_x_get_y", x: 2, y: 1, percent_bp: 10000 }, "Buy 2 get 1 free"],
    [{ kind: "buy_x_get_y", x: 2, y: 1, percent_bp: 5000 }, "Buy 2 get 1 at 50% off"],
    [{ kind: "basket_threshold", min_spend_minor: 2000, amount_minor: 200 }, "Spend 20.00, get 2.00 off"],
    [{ kind: "basket_threshold", min_spend_minor: 2000, percent_bp: 500 }, "Spend 20.00, get 5% off"],
  ] as const)("%o", (over, expected) => {
    expect(text(over)).toBe(expected);
  });
});

describe("promotionText (ar)", () => {
  beforeAll(() => initI18n("ar"));
  afterAll(() => initI18n("en"));

  it.each([
    [{ kind: "percent_off", percent_bp: 1000 }, "خصم 10%"],
    [{ kind: "amount_off", amount_minor: 150 }, "خصم 1.50"],
    [{ kind: "fixed_price", price_minor: 999 }, "بسعر 9.99 فقط"],
    [{ kind: "x_for_price", x: 3, price_minor: 500 }, "3 بـ 5.00"],
    [{ kind: "buy_x_get_y", x: 2, y: 1, percent_bp: 10000 }, "اشترِ 2 واحصل على 1 مجاناً"],
    [{ kind: "buy_x_get_y", x: 2, y: 1, percent_bp: 5000 }, "اشترِ 2 واحصل على 1 بخصم 50%"],
    [{ kind: "basket_threshold", min_spend_minor: 2000, amount_minor: 200 }, "أنفق 20.00 واحصل على خصم 2.00"],
    [{ kind: "basket_threshold", min_spend_minor: 2000, percent_bp: 500 }, "أنفق 20.00 واحصل على خصم 5%"],
  ] as const)("%o", (over, expected) => {
    expect(text(over)).toBe(expected);
  });
});

describe("promotionName", () => {
  const name = { ar: "عرض", en: "Deal", ku: "داشکاندن" };
  it("takes the locale's name, then its language, then the store default, then any", () => {
    expect(promotionName(name, "en", "ar")).toBe("Deal");
    expect(promotionName(name, "en-GB", "ar")).toBe("Deal");
    expect(promotionName(name, "fr", "ar")).toBe("عرض");
    expect(promotionName({ ku: "داشکاندن" }, "fr", "ar")).toBe("داشکاندن");
    expect(promotionName({}, "en", "ar")).toBe("");
  });
});
