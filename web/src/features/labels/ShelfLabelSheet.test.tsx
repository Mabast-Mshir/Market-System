import { render } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";
import { initI18n } from "../../i18n";
import { STORE } from "../products/testUtils";
import { ShelfLabelSheet } from "./ShelfLabelSheet";
import { label } from "./testData";

beforeAll(() => initI18n("en"));

const many = (n: number) => Array.from({ length: n }, (_, i) => label({ product_id: `p${i}`, name: `Item ${i}` }));
const show = (labels = many(24), start = 5) =>
  render(<ShelfLabelSheet labels={labels} sheet="a4_3x8" start={start} store={STORE} />).container;

describe("ShelfLabelSheet", () => {
  it("lays out 24 positions per sheet, leaving the used ones empty", () => {
    const pages = show().querySelectorAll(".label-sheet");
    expect(pages).toHaveLength(2);
    const cells = pages[0].querySelectorAll(".label-cell");
    expect(cells).toHaveLength(24);
    expect([...cells].slice(0, 4).map((c) => c.textContent)).toEqual(["", "", "", ""]);
    expect(cells[4]).toHaveTextContent("Item 0");
    expect(pages[1].querySelectorAll(".label-cell")).toHaveLength(4);
  });

  it("shows price, unit price, barcode, promotion with its last day and the member price", () => {
    const c = show([
      label({
        unit_price_text_kind: "per_kg", unit_type: "weight", price_minor: 1250, member_price_minor: 900,
        barcode: "4006381333931",
        promotion: {
          summary: { kind: "x_for_price", x: 3, y: null, percent_bp: null, amount_minor: null, price_minor: 500, min_spend_minor: null },
          ends_at: "2026-12-26T00:00:00Z",
        },
      }),
    ], 1);
    expect(c.querySelector(".label__name")).toHaveAttribute("dir", "auto");
    expect(c.querySelector(".label__price")).toHaveTextContent("$12.50");
    expect(c.querySelector(".label__unit")).toHaveTextContent("$12.50 per kg");
    expect(c.querySelector(".label__digits")).toHaveAttribute("dir", "ltr");
    expect(c.querySelector("svg.label__barcode rect")).not.toBeNull();
    expect(c.querySelector("svg.label__barcode")).toHaveAttribute("preserveAspectRatio", "none");
    expect(c.querySelector(".label__promo")).toHaveTextContent("3 for $5.00 · until Dec 25, 2026");
    expect(c.querySelector(".label__member")).toHaveTextContent("$9.00");
  });

  it("leaves products with no price out", () => {
    const c = show([label({ price_minor: null, name: "Unpriced" }), label({ name: "Priced" })], 1);
    expect(c).not.toHaveTextContent("Unpriced");
    expect(c.querySelectorAll(".label-cell")).toHaveLength(1);
  });
});
