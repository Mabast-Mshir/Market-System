import { render, screen, within } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { initI18n } from "../../i18n";
import { STORE } from "../products/testUtils";
import { OrderSheet, printOrderSheet } from "./OrderSheet";
import { order, orderLine, rice } from "./testData";

beforeAll(() => initI18n("en"));
const NOW = new Date("2026-12-20T22:30:00Z");
const show = (over: Partial<Parameters<typeof OrderSheet>[0]> = {}) =>
  render(<OrderSheet order={order()} store={STORE} costs={false} now={NOW} {...over} />);
const cells = (name: RegExp) => within(screen.getByRole("row", { name })).getAllByRole("cell").map((c) => c.textContent);

describe("OrderSheet", () => {
  it("names the shop, the order, the supplier and the dates, and lists packs × size", () => {
    show({ order: order({ notes: "ring the bell" }) });
    const sheet = screen.getByRole("article");
    for (const text of ["Main Store", "PO-000001", "Acme Foods", "Dec 20, 2026", "Dec 28, 2026"]) expect(sheet).toHaveTextContent(text);
    expect(cells(/Milk/)).toEqual(["1", "AC-1", "Milk", "3 × 12 pieces", "36 pieces"]);
    expect(cells(/Rice/)).toEqual(["2", "—", "Rice", "2 × 5.000 kg", "10.000 kg"]);
    expect(sheet).not.toHaveTextContent("ring the bell"); // notes are for the shop
  });

  it("has no costs unless they are asked for", () => {
    const { container, rerender } = show();
    expect(container.textContent).not.toMatch(/cost|total|\$|6\.00|38\.00/i);
    rerender(<OrderSheet order={order()} store={STORE} costs now={NOW} />);
    expect(cells(/Milk/).slice(-2)).toEqual(["$6.00", "$18.00"]);
    expect(screen.getByRole("row", { name: /Order total/ })).toHaveTextContent("$38.00");
  });

  it("leaves an unknown cost empty and gives no total (R67)", () => {
    const { container } = show({ costs: true, order: order({ lines: [orderLine(), rice({ pack_cost_minor: null })], total_cost_minor: null }) });
    expect(cells(/Milk/).slice(-2)).toEqual(["$6.00", "$18.00"]);
    expect(cells(/Rice/).slice(-2)).toEqual(["—", "—"]);
    expect(container).not.toHaveTextContent(/missing|Order total/);
  });

  it("is in the shop's language, whatever the user's is", () => {
    show({ store: { ...STORE, default_locale: "ar", timezone: "Asia/Baghdad" } });
    const sheet = screen.getByRole("article");
    expect(sheet).toHaveAttribute("dir", "rtl");
    expect(sheet).toHaveTextContent("أمر شراء");
    expect(sheet).toHaveTextContent("حليب");
    expect(sheet).not.toHaveTextContent("Milk");
  });

  it("prints under its own body class and cleans up", () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {
      expect(document.body).toHaveClass("printing-order");
      expect(document.getElementById("order-print-root")).toHaveTextContent("PO-000001");
    });
    printOrderSheet({ order: order(), store: STORE, costs: false, now: NOW });
    expect(print).toHaveBeenCalledOnce();
    window.dispatchEvent(new Event("afterprint"));
    expect(document.body).not.toHaveClass("printing-order");
    expect(document.getElementById("order-print-root")).toBeNull();
    print.mockRestore();
  });
});
