import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt, STORE } from "../products/testUtils";
import { CheckoutSettingsPage } from "./CheckoutSettingsPage";
import { gtinCheckDigit } from "./scale";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const settings = () => ({
  tax_rounding: "half_up",
  cash_rounding_minor: 5,
  denominations: [100, 500],
  tenders: [
    { code: "cash", kind: "cash", label: { en: "Cash", ar: "نقداً" }, requires_reference: false },
    { code: "card", kind: "recorded", label: { en: "Card", ar: "بطاقة" }, requires_reference: true },
  ],
  refund_limit_minor: null,
  price_override_max_bp: 1000,
  blind_close: false,
  receipt_email_enabled: false,
  till_idle_lock_minutes: 5,
  loyalty_enabled: false,
  earn_points: 1,
  earn_per_minor: 100,
  redeem_points: 100,
  redeem_value_minor: 100,
  min_redeem_points: 0,
  points_expiry_months: 0,
  gift_card_min_load_minor: 100,
  gift_card_max_balance_minor: 100000,
  gift_card_reload: true,
  gift_card_expiry_months: 0,
  store_credit_refunds: "no_receipt",
  store_credit_expiry_months: 0,
  markdown_prefix: "29",
  markdown_max_bp: 9000,
  markdown_label_size: "58x40",
  shelf_label_sheet: "a4_3x8",
  expiry_alert_days: 3,
  reorder_sales_days: 28,
  reorder_cover_days: 7,
  receipt_header: { legal_name: "Shop" },
  scale_layouts: [{ pattern: "21IIIIIVVVVVC", value_kind: "weight_g", value_scale: 1 }],
});

type Call = [string, (RequestInit & { json?: any }) | undefined];
const puts = () => (mocked.mock.calls as Call[]).filter(([, i]) => i?.method === "PUT");

beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/api/settings/checkout" && !init?.method) return settings();
    if (path === "/api/settings/checkout" && init?.method === "PUT") return settings();
    throw new Error(`unexpected ${path}`);
  });
});

const routes = <Route path="/settings/checkout" element={<CheckoutSettingsPage />} />;
const PERMS = ["settings.manage"];
const withExponent = (currency_exponent: number) => ({
  me: { id: "u1", username: "m", display_name: "Mona", role: "admin", permissions: PERMS, store: { ...STORE, currency_exponent } },
});

async function setDenominations(text: string) {
  const input = await screen.findByLabelText("Denominations");
  await userEvent.clear(input);
  await userEvent.type(input, text);
}

describe("CheckoutSettingsPage", () => {
  it("loads the current settings into the form", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    expect(await screen.findByLabelText("Denominations")).toHaveValue("1.00, 5.00");
    expect(screen.getByLabelText("Cash rounding")).toHaveValue("0.05");
    expect(screen.getByLabelText("Refund limit")).toHaveValue("");
  });

  it("denominations entered in major units are sent in minor units (exponent 2)", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await setDenominations("0.25, 0.5, 1");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({ denominations: [25, 50, 100] });
  });

  it("denominations entered in major units are sent in minor units (exponent 0)", async () => {
    renderAt("/settings/checkout", routes, PERMS, withExponent(0));
    await setDenominations("250, 1000");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({ denominations: [250, 1000] });
  });

  it("shows a field error and sends nothing for an invalid amount", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await setDenominations("0.255");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByText(/Enter amounts like/)).toBeInTheDocument();
    expect(puts()).toHaveLength(0);
  });

  it("saves the days of expiry warnings and order suggestions, within the server's limits", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    const type = async (label: string, text: string) => {
      const field = await screen.findByLabelText(label);
      await userEvent.clear(field);
      await userEvent.type(field, text);
    };
    await type("Warn before expiry (days)", "0");
    await type("Days of sales to look at", "5");
    await type("Days an order should last", "10");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByText("Enter 7 to 90 days")).toBeInTheDocument();
    expect(puts()).toHaveLength(0);
    await type("Days of sales to look at", "14");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({ expiry_alert_days: 0, reorder_sales_days: 14, reorder_cover_days: 10 });
  });

  it("scale layout preview decodes sample", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    const body = "210012301255";
    await userEvent.type(await screen.findByLabelText("Sample barcode 1"), body + gtinCheckDigit(body));
    const preview = screen.getByTestId("scale-preview-0");
    expect(within(preview).getByText("123")).toHaveAttribute("dir", "ltr");
    expect(preview).toHaveTextContent("1255 g");
  });

  it("preview reports a bad check digit", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await userEvent.type(await screen.findByLabelText("Sample barcode 1"), "2100123012550");
    expect(screen.getByTestId("scale-preview-0")).toHaveTextContent("check digit");
  });

  it("shows translated error for overlapping layouts", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Add layout" }));
    const patterns = screen.getAllByLabelText(/^Pattern/);
    await userEvent.clear(patterns[1]);
    await userEvent.type(patterns[1], "21IIIIXVVVVVC");
    mocked.mockImplementation(async (_p: string, init?: RequestInit) => {
      if (init?.method === "PUT") throw new ApiError(422, "layout_overlap", "Invalid scale layouts: layout_overlap");
      return settings();
    });
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Two scale layouts start with the same two digits");
  });

  it("falls back to a generic message for an unknown code", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await setDenominations("2");
    mocked.mockImplementation(async (_p: string, init?: RequestInit) => {
      if (init?.method === "PUT") throw new ApiError(422, "something_new", "");
      return settings();
    });
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Some of the values are not valid");
  });

  it("turns emailed receipts on", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    const box = await screen.findByRole("checkbox", { name: "Email receipts to members who ask for them" });
    expect(box).not.toBeChecked();
    await userEvent.click(box);
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({ receipt_email_enabled: true });
  });

  it("sends the sticker and label sheet settings", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    const prefix = await screen.findByLabelText("Sticker prefix");
    await userEvent.clear(prefix);
    await userEvent.type(prefix, "28");
    const limit = screen.getByLabelText("Largest reduction (basis points)");
    await userEvent.clear(limit);
    await userEvent.type(limit, "5000");
    await userEvent.selectOptions(screen.getByLabelText("Sticker size"), "40x30");
    await userEvent.selectOptions(screen.getByLabelText("Shelf label sheet"), "a4_2x7");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({
      markdown_prefix: "28", markdown_max_bp: 5000, markdown_label_size: "40x30", shelf_label_sheet: "a4_2x7",
    });
  });

  it("shows a prefix clash on the prefix field until it is edited", async () => {
    mocked.mockImplementation(async (_p: string, init?: RequestInit) => {
      if (init?.method === "PUT") throw new ApiError(422, "markdown_prefix_clash", "clash");
      return settings();
    });
    renderAt("/settings/checkout", routes, PERMS);
    const prefix = await screen.findByLabelText("Sticker prefix");
    await userEvent.clear(prefix);
    await userEvent.type(prefix, "21");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(prefix).toHaveAttribute("aria-invalid", "true"));
    expect(prefix).toHaveAccessibleDescription("A scale label already uses that prefix");
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.type(prefix, "{Backspace}2");
    expect(prefix).not.toHaveAttribute("aria-invalid");
  });

  it("edits the tender list", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Add tender" }));
    await userEvent.type(screen.getByLabelText("Tender code 3"), "voucher");
    await userEvent.type(screen.getByLabelText("Tender label (English) 3"), "Voucher");
    await userEvent.type(screen.getByLabelText("Tender label (Arabic) 3"), "قسيمة");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(Object.keys(puts()[0][1]!.json)).toEqual(["tenders"]);
    expect(puts()[0][1]!.json.tenders[2]).toEqual({
      code: "voucher", kind: "recorded", label: { en: "Voucher", ar: "قسيمة" }, requires_reference: false,
    });
  });

  it("an unedited form cannot be saved and sends nothing", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    const save = await screen.findByRole("button", { name: "Save settings" });
    expect(save).toBeDisabled();
    await userEvent.click(save);
    expect(puts()).toHaveLength(0);
  });

  it("editing one field sends only that field", async () => {
    mocked.mockImplementation(async (_p: string, init?: { method?: string; json?: unknown }) =>
      init?.method === "PUT" ? { ...settings(), ...(init.json as object) } : settings());
    renderAt("/settings/checkout", routes, PERMS);
    const idle = await screen.findByLabelText("Idle lock (minutes)");
    await userEvent.clear(idle);
    await userEvent.type(idle, "10");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({ till_idle_lock_minutes: 10 });
    // after saving, the saved values are the new baseline
    await waitFor(() => expect(screen.getByRole("button", { name: "Save settings" })).toBeDisabled());
  });

  it("clearing the refund limit and a receipt-header field is sent so they clear", async () => {
    const withLimit = { ...settings(), refund_limit_minor: 2000, receipt_header: { legal_name: "Shop", phone: "123" } };
    mocked.mockImplementation(async (_p: string, init?: RequestInit) => (init?.method === "PUT" ? withLimit : withLimit));
    renderAt("/settings/checkout", routes, PERMS);
    const phone = await screen.findByLabelText("Phone");
    await userEvent.clear(phone);
    await userEvent.clear(screen.getByLabelText("Refund limit"));
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({ refund_limit_minor: null, receipt_header: { legal_name: "Shop" } });
  });

  it("saves the loyalty settings, money entered in major units", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await userEvent.click(await screen.findByLabelText("Loyalty points"));
    for (const [label, value] of [
      ["Points earned", "2"], ["For every amount spent", "5"], ["Points to redeem", "200"],
      ["Are worth", "1.50"], ["Fewest points per payment", "50"], ["Points expire after (months)", "12"],
    ]) {
      const input = screen.getByLabelText(label);
      await userEvent.clear(input);
      await userEvent.type(input, value);
    }
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({
      loyalty_enabled: true, earn_points: 2, earn_per_minor: 500, redeem_points: 200,
      redeem_value_minor: 150, min_redeem_points: 50, points_expiry_months: 12,
    });
  });

  it("adds a points tender with the code the server requires and no reference", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Add tender" }));
    await userEvent.click(screen.getByLabelText("Needs a reference 3"));
    await userEvent.selectOptions(screen.getByLabelText("Tender kind 3"), "points");
    expect(screen.getByLabelText("Tender code 3")).toHaveValue("points");
    expect(screen.getByLabelText("Needs a reference 3")).not.toBeChecked();
    expect(screen.getByLabelText("Needs a reference 3")).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Tender label (English) 3"), "Points");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json.tenders[2]).toEqual({ code: "points", kind: "points", label: { en: "Points", ar: "" }, requires_reference: false });
  });
});

describe("CheckoutSettingsPage: gift cards and store credit", () => {
  it("sends only the changed gift card and store credit settings, money in minor units", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    const min = await screen.findByLabelText("Smallest load");
    expect(min).toHaveValue("1.00");
    await userEvent.clear(min);
    await userEvent.type(min, "5");
    await userEvent.clear(screen.getByLabelText("Largest card balance"));
    await userEvent.type(screen.getByLabelText("Largest card balance"), "500.00");
    await userEvent.click(screen.getByLabelText("Cards can be topped up"));
    await userEvent.clear(screen.getByLabelText("Gift cards expire after (months, 0 = never)"));
    await userEvent.type(screen.getByLabelText("Gift cards expire after (months, 0 = never)"), "24");
    await userEvent.selectOptions(screen.getByLabelText("Refunds to store credit"), "always");
    await userEvent.clear(screen.getByLabelText("Store credit expires after (months, 0 = never)"));
    await userEvent.type(screen.getByLabelText("Store credit expires after (months, 0 = never)"), "12");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][1]!.json).toEqual({
      gift_card_min_load_minor: 500, gift_card_max_balance_minor: 50000, gift_card_reload: false,
      gift_card_expiry_months: 24, store_credit_refunds: "always", store_credit_expiry_months: 12,
    });
  });

  it("a gift card or store credit tender takes the kind as its code and no reference", async () => {
    renderAt("/settings/checkout", routes, PERMS);
    await userEvent.selectOptions(await screen.findByLabelText("Tender kind 2"), "gift_card");
    expect(screen.getByLabelText("Tender code 2")).toHaveValue("gift_card");
    expect(screen.getByLabelText("Tender code 2")).toHaveAttribute("readonly");
    expect(screen.getByLabelText("Needs a reference 2")).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Add tender" }));
    await userEvent.selectOptions(screen.getByLabelText("Tender kind 3"), "store_credit");
    await userEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect((puts()[0][1]!.json as { tenders: object[] }).tenders.slice(1)).toMatchObject([
      { code: "gift_card", kind: "gift_card", requires_reference: false },
      { code: "store_credit", kind: "store_credit", requires_reference: false },
    ]);
  });
});
