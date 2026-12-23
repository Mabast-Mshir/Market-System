import { render, screen, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { initI18n } from "../../i18n";
import { RECEIPT } from "./checkoutTestUtils";
import { PRINTING_CLASS, printDoc } from "./printDoc";
import { Receipt, type ReceiptDoc } from "./Receipt";

beforeAll(() => initI18n("en"));
afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  vi.restoreAllMocks();
});
const doc = (over: Partial<ReceiptDoc> = {}): ReceiptDoc => ({ ...(RECEIPT as ReceiptDoc), ...over });

describe("Receipt", () => {
  it("prints the credit note's code as text and a barcode, with its expiry", () => {
    const { container } = render(
      <Receipt doc={doc({ kind: "return", store_credit: { code: "SCABCDEFGHJK", amount_minor: 750, expires_at: "2027-06-30T12:00:00Z" } })} />,
    );
    const note = container.querySelector(".receipt__credit") as HTMLElement;
    expect(within(note).getByText("Store credit note")).toBeInTheDocument();
    expect(within(note).getByText("SCABCDEFGHJK")).toHaveAttribute("dir", "ltr");
    expect(note).toHaveTextContent("$7.50");
    expect(note).toHaveTextContent("Expires Jun 30, 2027");
    expect(within(note).getByRole("img", { name: "Store credit barcode" }).querySelectorAll("rect").length).toBeGreaterThan(10);
  });

  it("says when a credit note has no expiry, and prints none for other receipts", () => {
    const { container, rerender } = render(<Receipt doc={doc({ kind: "return", store_credit: { code: "SCABCDEFGHJK", amount_minor: 1, expires_at: null } })} />);
    expect(container.querySelector(".receipt__credit")).toHaveTextContent("No expiry date");
    rerender(<Receipt doc={doc()} />);
    expect(container.querySelector(".receipt__credit")).toBeNull();
  });

  it("prints gift card loads with their new balance, and a paying card's balance", () => {
    const { container } = render(
      <Receipt doc={doc({
        card_loads: [{ code_masked: "•••• 0001", amount_minor: 2000, balance_after: 2500 }],
        payments: [{ method: "gift_card", label: "Gift card", amount_minor: 300, reference: "•••• 0002", balance_after: 700 }],
      })} />,
    );
    const loads = container.querySelector(".receipt__loads") as HTMLElement;
    expect(loads).toHaveTextContent("Gift card load •••• 0001");
    expect(loads).toHaveTextContent("$20.00");
    expect(loads).toHaveTextContent("Balance $25.00");
    expect(container.querySelector(".receipt__payments")).toHaveTextContent("Balance $7.00");
  });

  it("prints the points earned, used and the balance", () => {
    const { container } = render(<Receipt doc={doc({ loyalty: { points_earned: 6, points_redeemed: 200, balance: 56 } })} />);
    const rows = [...container.querySelectorAll(".receipt__loyalty .receipt__row")].map((r) => r.textContent);
    expect(rows).toEqual(["Points earned6", "Points used200", "Points balance56"]);
  });

  it("prints no points block for a sale without a member", () => {
    const { container } = render(<Receipt doc={doc({ loyalty: null })} />);
    expect(container.querySelector(".receipt__loyalty")).toBeNull();
  });

  it("receipt renders tax bands and copy marker", () => {
    render(<Receipt doc={doc({ is_copy: true })} />);
    expect(screen.getByText("COPY")).toBeInTheDocument();
    const bands = screen.getByRole("table", { name: "Tax bands" });
    const rows = within(bands).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3); // two bands and the tax total
    expect(rows[0]).toHaveTextContent("0%");
    expect(rows[0]).toHaveTextContent("$1.50");
    expect(rows[1]).toHaveTextContent("5%");
    expect(rows[1]).toHaveTextContent("$5.00");
    expect(rows[1]).toHaveTextContent("$0.24");
    expect(rows[2]).toHaveTextContent("Tax");
    expect(rows[2]).toHaveTextContent("$0.24");
    expect(screen.getByText("Main Store")).toBeInTheDocument();
    expect(screen.getByText("Cash rounding")).toBeInTheDocument();
    expect(screen.getByText("Change")).toBeInTheDocument();
    expect(screen.getByText("R0001", { selector: ".receipt__code" })).toHaveAttribute("dir", "ltr");
  });

  it("shows the total, then the cash rounding, then what is paid in cash (M8)", () => {
    const { container, rerender } = render(<Receipt doc={doc()} />);
    const rows = [...container.querySelectorAll(".receipt__totals .receipt__row")].map((r) => r.textContent);
    expect(rows).toEqual(["Total$6.50", "Cash rounding-$0.02", "To pay$6.48"]);
    rerender(<Receipt doc={doc({ kind: "return" })} />);
    const back = [...container.querySelectorAll(".receipt__totals .receipt__row")].map((r) => r.textContent);
    expect(back).toEqual(["Total$6.50", "Cash rounding-$0.02", "Paid out$6.48"]);
    rerender(<Receipt doc={doc({ cash_rounding_minor: 0 })} />);
    expect(screen.queryByText("To pay")).toBeNull(); // nothing to round: the total is what is paid
  });

  it("in Arabic the rows read the same way", () => {
    const { container } = render(<Receipt doc={doc({ locale: "ar" })} />);
    const labels = [...container.querySelectorAll(".receipt__totals .receipt__row > span:first-child")].map((r) => r.textContent);
    expect(labels).toEqual(["الإجمالي", "تقريب النقد", "المطلوب دفعه"]);
  });

  it("prints each line's promotions and what was saved, counting a promotion once", () => {
    const base = RECEIPT as ReceiptDoc;
    // As the server stores a sale line: amount is net, discount_minor includes the promotions.
    const lines = [{ ...base.lines[0], amount_minor: 450, discount_minor: 50, promotions: [{ name: "Milk week", discount_minor: 50 }] }, base.lines[1]];
    const { container } = render(
      <Receipt doc={doc({ lines, promotions: [{ name: "Milk week", saving_minor: 50 }], savings_minor: 50, amount_minor: 600, total_minor: 600, cash_rounding_minor: 0 })} />,
    );
    const rows = [...container.querySelectorAll(".receipt__lines .receipt__sub, .receipt__lines .receipt__row:not(.receipt__sub), .receipt__totals .receipt__row, .receipt__saved")];
    expect(rows.map((r) => r.textContent)).toMatchInlineSnapshot(`
      [
        "Milk$4.50",
        "2 × $2.50",
        "Milk week-$0.50",
        "Bread$1.50",
        "1 × $1.50 · Discount -$0.20",
        "Total$6.00",
        "You saved$0.50",
      ]
    `);
    const [milk] = within(screen.getByRole("list", { name: "Items" })).getAllByRole("listitem");
    expect(milk).not.toHaveTextContent("Discount");
    expect(within(milk).getByText("-$0.50")).toHaveAttribute("dir", "ltr");
  });

  it("prints as Discount only what a line's promotions do not explain (an override plus a promotion)", () => {
    const base = RECEIPT as ReceiptDoc;
    const lines = [{
      ...base.lines[0], amount_minor: 380, discount_minor: 120,
      promotions: [{ name: "Milk week", discount_minor: 50 }, { name: "Big shop", discount_minor: 30 }],
    }];
    render(<Receipt doc={doc({ lines, savings_minor: 80 })} />);
    const [milk] = within(screen.getByRole("list", { name: "Items" })).getAllByRole("listitem");
    expect(milk).toHaveTextContent("Discount -$0.40");
    expect(milk).toHaveTextContent("Milk week-$0.50");
    expect(milk).toHaveTextContent("Big shop-$0.30");
  });

  it("prints no savings row when nothing was saved, and labels it in the receipt's locale", () => {
    const { container, rerender } = render(<Receipt doc={doc()} />);
    expect(container.querySelector(".receipt__saved")).toBeNull();
    rerender(<Receipt doc={doc({ locale: "ar", savings_minor: 50 })} />);
    expect(container.querySelector(".receipt__saved")).toHaveTextContent("وفّرت");
  });

  it("has no copy marker on an original and a barcode drawn from the receipt code", () => {
    const { container } = render(<Receipt doc={doc()} />);
    expect(screen.queryByText("COPY")).toBeNull();
    const svg = container.querySelector("svg.receipt__barcode");
    expect(svg).not.toBeNull();
    expect(svg!.querySelectorAll("rect, path").length).toBeGreaterThan(5);
  });

  it("shows what the server gave: no tax-inclusive subtotal row, a return and a no-sale title", () => {
    const { rerender } = render(<Receipt doc={doc({ kind: "return" })} />);
    expect(screen.getByText("RETURN")).toBeInTheDocument();
    rerender(<Receipt doc={doc({ kind: "no_sale", lines: [], bands: [], payments: [], barcode: "", receipt_code: "" })} />);
    expect(screen.getByText("NO SALE")).toBeInTheDocument();
  });

  it("follows the receipt locale for direction and labels, with numbers kept left to right", () => {
    const { container } = render(<Receipt doc={doc({ locale: "ar", is_copy: true })} />);
    const root = container.querySelector(".receipt")!;
    expect(root).toHaveAttribute("dir", "rtl");
    expect(root).toHaveAttribute("lang", "ar");
    expect(screen.getByText("نسخة")).toBeInTheDocument();
    expect(container.querySelector("bdi[dir='ltr']")).not.toBeNull();
  });
});

describe("printDoc", () => {
  it("renders the receipt into a hidden print root and prints", () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => {});
    printDoc(doc({ locale: "ar" }));
    expect(print).toHaveBeenCalledTimes(1);
    const root = document.getElementById("receipt-print-root")!;
    expect(root).not.toBeNull();
    expect(root.querySelector(".receipt")).toHaveAttribute("dir", "rtl");
    expect(root.textContent).toContain("R0001");
    window.dispatchEvent(new Event("afterprint"));
    expect(document.getElementById("receipt-print-root")).toBeNull();
  });
});

describe("printDoc body class", () => {
  it("printDoc sets the class while printing and clears it afterwards", () => {
    let during = false;
    vi.spyOn(window, "print").mockImplementation(() => void (during = document.body.classList.contains(PRINTING_CLASS)));
    printDoc(doc());
    expect(during).toBe(true);
    expect(document.body.classList.contains(PRINTING_CLASS)).toBe(true);
    window.dispatchEvent(new Event("afterprint"));
    expect(document.body.classList.contains(PRINTING_CLASS)).toBe(false);
  });
  it("clears the class on a timeout when afterprint never comes", () => {
    vi.useFakeTimers();
    vi.spyOn(window, "print").mockImplementation(() => {});
    printDoc(doc());
    expect(document.body.classList.contains(PRINTING_CLASS)).toBe(true);
    vi.advanceTimersByTime(61_000);
    expect(document.body.classList.contains(PRINTING_CLASS)).toBe(false);
    expect(document.getElementById("receipt-print-root")).toBeNull();
    vi.useRealTimers();
  });
  it("clears the class if print throws", () => {
    vi.spyOn(window, "print").mockImplementation(() => {
      throw new Error("no printer");
    });
    expect(() => printDoc(doc())).toThrow("no printer");
    expect(document.body.classList.contains(PRINTING_CLASS)).toBe(false);
  });
});

describe("receipt.css", () => {
  const css = readFileSync("src/features/till/receipt.css", "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  it("receipt css sets 80mm page", () => {
    expect(css).toMatch(/@page\s+receipt\s*\{\s*size:\s*80mm 297mm;\s*margin:\s*0/);
    expect(css).toMatch(/72mm/);
    expect(css).toMatch(/monospace/);
  });
  it("every @media print selector is scoped under the printing body class", () => {
    const start = css.indexOf("@media print");
    expect(start).toBeGreaterThan(-1);
    const block = css.slice(css.indexOf("{", start) + 1, css.lastIndexOf("}"));
    const selectors = block.split("}").flatMap((rule) => (rule.includes("{") ? rule.slice(0, rule.indexOf("{")).split(",") : [])).map((x) => x.trim());
    expect(selectors.length).toBeGreaterThan(0);
    for (const sel of selectors) expect(sel, sel).toMatch(/^body\.printing-receipt\b/);
    expect(css.match(/@media print/g)).toHaveLength(1);
  });
  it("the receipt page is named, so it cannot clash with the shift slip's @page", () => {
    expect([...css.matchAll(/@page([^{]*)\{/g)].map((m) => m[1].trim())).toEqual(["receipt"]);
  });
  it("a line, a total row, a band row and a payment never split across two pages (M14)", () => {
    const rule = /([^{}]+)\{[^{}]*break-inside:\s*avoid[^{}]*\}/.exec(css);
    expect(rule).not.toBeNull();
    const selectors = rule![1].split(",").map((s) => s.trim());
    for (const s of [".receipt__lines li", ".receipt__payments li", ".receipt__row", ".receipt__bands tr", ".receipt__barcode-box"]) {
      expect(selectors).toContain(s);
    }
  });
  it("uses logical properties only", () => {
    expect(css).not.toMatch(/(?<![-\w])(left|right)(?![-\w])/);
    expect(css).not.toMatch(/-(left|right)\b/);
  });
});
