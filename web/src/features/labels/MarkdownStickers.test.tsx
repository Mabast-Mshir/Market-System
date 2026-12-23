import { render } from "@testing-library/react";
import { beforeAll, describe, expect, it } from "vitest";
import { initI18n } from "../../i18n";
import { STORE } from "../products/testUtils";
import { MarkdownStickers } from "./MarkdownStickers";

beforeAll(() => initI18n("en"));

const sticker = {
  code: "2900000000018", name: { en: "Milk", ar: "حليب" }, original_minor: 250, price_minor: 100,
  use_by: "2026-12-25", quantity_grams: null,
};

describe("MarkdownStickers", () => {
  it("shows REDUCED, the old price struck through, the new price, use-by and the code", () => {
    const { container } = render(<MarkdownStickers stickers={[sticker, sticker]} size="50x30" store={STORE} />);
    const all = container.querySelectorAll(".sticker");
    expect(all).toHaveLength(2);
    const one = all[0];
    expect(one).toHaveClass("sticker--50x30");
    expect(one).toHaveTextContent("REDUCED");
    expect(one).toHaveTextContent("Milk");
    expect(one.querySelector("s")).toHaveTextContent("$2.50");
    expect(one.querySelector(".sticker__new")).toHaveTextContent("$1.00");
    expect(one).toHaveTextContent("Use by Dec 25, 2026");
    expect(one.querySelector("svg.sticker__barcode rect")).not.toBeNull();
    expect(one.querySelector(".sticker__digits")).toHaveTextContent("2900000000018");
  });

  it("shows the weight of a weighed pack and no use-by line when there is none", () => {
    const { container } = render(
      <MarkdownStickers stickers={[{ ...sticker, use_by: null, quantity_grams: 1250 }]} size="58x40" store={STORE} />,
    );
    expect(container).toHaveTextContent("1.250 kg");
    expect(container).not.toHaveTextContent("Use by");
  });
});
