import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { ZReportPage } from "./ZReportPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

vi.mock("../till/printDoc", () => ({ printWithBodyClass: vi.fn() }));
import { printWithBodyClass } from "../till/printDoc";

beforeAll(() => initI18n("en"));

const report = (over: Record<string, unknown> = {}) => ({
  business_day: "2026-12-20", till: null,
  sales: { count: 3, amount_minor: 9000, tax_minor: 500, total_minor: 10000, discount_minor: 100, cash_rounding_minor: -5, goods_total_minor: 8000, card_loads_minor: 2000 },
  stored_value: { gift_cards_activated: 2, loads_minor: 2000, redeemed_by_kind: { gift_card: 700, store_credit: 300 }, refunded_to_cards_minor: 150, store_credit_issued_minor: 450 },
  loyalty: { points_earned: 1270, points_redeemed: 200, points_reversed: 15 },
  tax_bands: [{ rate_bp: 500, amount_minor: 9000, tax_minor: 500 }],
  tenders: [{ method: "cash", sales_minor: 6000, refunds_minor: 1000, net_minor: 5000 }],
  refunds: { count: 1, with_receipt_minor: 1000, without_receipt_minor: 0, total_minor: 1000, cash_rounding_minor: 0 },
  voids: { lines_count: 2, lines_minor: 300, baskets_count: 1, baskets_minor: 800 },
  drawer: { no_sales: 4, reprints: 3 },
  cash: { floats_minor: 2000, sales_minor: 6000, refunds_minor: 1000, paid_in_minor: 0, paid_out_minor: 0, pickups_minor: 3000, expected_minor: 4000 },
  shifts: [{ id: "sh1", till_code: "T1", cashier: "Sara", opened_at: "2026-12-20T05:00:00Z", closed_at: "2026-12-20T15:00:00Z",
    expected_minor: 4000, counted_minor: 3800, variance_minor: -200, spans_cutoff: false }],
  variance_minor: -200, open_shifts: 0, shifts_spanning_cutoff: 0, manual: { count: 1, total_minor: 700 },
  promotions: [
    { promotion_id: "pr1", name: { en: "Milk week" }, count_sales: 7, discount_minor: 350 },
    { promotion_id: "pr2", name: { ar: "عرض الخبز" }, count_sales: 2, discount_minor: 40 },
  ],
  ...over,
});

const calls = () => mocked.mock.calls.map(([p]) => p as string);
const routes = <Route path="/reports/z" element={<ZReportPage />} />;

beforeEach(() => {
  mocked.mockReset();
  vi.mocked(printWithBodyClass).mockReset();
  mocked.mockImplementation(async (path: string) => {
    if (path.startsWith("/api/reports/z")) return report();
    if (path === "/api/settings/checkout") return { tenders: [{ code: "cash", kind: "cash", label: { en: "Cash money", ar: "نقد" }, requires_reference: false }] };
    if (path === "/api/tills") return [{ id: "till-1", code: "T1", name: "Front", is_active: true, has_device: true, device_registered_at: null }];
    throw new Error(`unexpected ${path}`);
  });
});

describe("ZReportPage", () => {
  it("z report shows sections and store-wide default", async () => {
    renderAt("/reports/z", routes, ["reports.view", "tills.manage"]);
    for (const name of ["Sales", "Tax bands", "Tenders", "Refunds", "Voids", "Cash", "Shifts", "Manual sales"]) {
      expect(await screen.findByRole("heading", { name })).toBeInTheDocument();
    }
    expect(screen.getByLabelText("Till")).toHaveValue("");
    expect(screen.getByRole("option", { name: "Whole store" })).toBeInTheDocument();
    const z = calls().find((p) => p.startsWith("/api/reports/z"))!;
    expect(z).toMatch(/^\/api\/reports\/z\?business_day=\d{4}-\d{2}-\d{2}$/);
    expect(z).not.toContain("till_id");
    expect(document.querySelector('[data-variance="short"]')).toHaveTextContent("short");
    expect(await screen.findByText("Cash money")).toBeInTheDocument(); // the configured label, not the code
  });

  it("shows no-sales and receipt reprints side by side: both open the drawer", async () => {
    renderAt("/reports/z", routes, ["reports.view"]);
    const section = (await screen.findByRole("heading", { name: "Drawer openings" })).closest("section")!;
    expect(within(section).getByRole("row", { name: /No sales/ })).toHaveTextContent("4");
    expect(within(section).getByRole("row", { name: /Receipt reprints/ })).toHaveTextContent("3");
  });

  it("lists the day's promotions with their sales and discount", async () => {
    renderAt("/reports/z", routes, ["reports.view"]);
    const section = (await screen.findByRole("heading", { name: "Promotions" })).closest("section")!;
    const rows = within(section).getAllByRole("row").slice(1).map((row) => within(row).getAllByRole("cell").map((c) => c.textContent));
    expect(rows).toEqual([["Milk week", "7", "$3.50"], ["عرض الخبز", "2", "$0.40"]]);
  });

  const loyaltyRows = async () => {
    const section = await screen.findByRole("region", { name: "Loyalty" });
    return within(section).getAllByRole("row").map((row) =>
      [within(row).getByRole("rowheader").textContent, within(row).getByRole("cell").textContent]);
  };

  it("shows the points earned, redeemed and reversed", async () => {
    renderAt("/reports/z", routes, ["reports.view"]);
    expect(await loyaltyRows()).toEqual([["Points earned", "1270"], ["Points redeemed", "200"], ["Points reversed", "15"]]);
  });

  it("keeps the loyalty section on a day without points", async () => {
    mocked.mockImplementation(async () => report({ loyalty: { points_earned: 0, points_redeemed: 0, points_reversed: 0 } }));
    renderAt("/reports/z", routes, ["reports.view"]);
    expect(await loyaltyRows()).toEqual([["Points earned", "0"], ["Points redeemed", "0"], ["Points reversed", "0"]]);
  });

  it("makes no tills request without tills.manage", async () => {
    renderAt("/reports/z", routes, ["reports.view"]);
    await screen.findByRole("heading", { name: "Sales" });
    expect(calls()).not.toContain("/api/tills");
  });

  it("sends the chosen till and day", async () => {
    renderAt("/reports/z", routes, ["reports.view", "tills.manage"]);
    await screen.findByRole("heading", { name: "Sales" });
    await userEvent.selectOptions(await screen.findByRole("option", { name: "T1" }).then(() => screen.getByLabelText("Till")), "till-1");
    fireEvent.change(screen.getByLabelText("Business day"), { target: { value: "2026-12-18" } });
    await waitFor(() =>
      expect(calls().some((p) => p.includes("till_id=till-1") && p.includes("business_day=2026-12-18"))).toBe(true),
    );
  });

  it("warns about shifts spanning the cut-off and colours an over variance", async () => {
    mocked.mockImplementation(async (path: string) => {
      if (path === "/api/tills") return [];
      return report({ shifts_spanning_cutoff: 2, open_shifts: 1, variance_minor: 150 });
    });
    renderAt("/reports/z", routes, ["reports.view"]);
    expect(await screen.findByText(/2 shifts ran past the end/)).toBeInTheDocument();
    expect(screen.getByText(/1 shift is still open/)).toBeInTheDocument();
    expect(document.querySelector('[data-variance="over"]')).toBeInTheDocument();
  });

  it("prints through the scoped body class", async () => {
    renderAt("/reports/z", routes, ["reports.view"]);
    await screen.findByRole("heading", { name: "Sales" });
    await userEvent.click(screen.getByRole("button", { name: "Print A4" }));
    expect(printWithBodyClass).toHaveBeenCalledWith("printing-zreport-a4");
    await userEvent.click(screen.getByRole("button", { name: "Print 80 mm" }));
    expect(printWithBodyClass).toHaveBeenCalledWith("printing-zreport-slip");
  });

  it("shows goods sales and gift cards sold apart", async () => {
    renderAt("/reports/z", routes, ["reports.view"]);
    const sales = (await screen.findByRole("heading", { name: "Sales" })).closest("section")!;
    expect(within(sales).getByRole("row", { name: /Goods sales/ })).toHaveTextContent("$80.00");
    expect(within(sales).getByRole("row", { name: /Gift cards sold/ })).toHaveTextContent("$20.00");
    const stored = screen.getByRole("heading", { name: "Gift cards and store credit" }).closest("section")!;
    for (const [name, value] of [["Gift cards activated", "2"], ["Loaded onto cards", "$20.00"], ["Paid by gift card", "$7.00"],
      ["Paid by store credit", "$3.00"], ["Refunded to cards", "$1.50"], ["Store credit issued", "$4.50"]]) {
      expect(within(stored).getByRole("row", { name: new RegExp(name) })).toHaveTextContent(value);
    }
  });
});
