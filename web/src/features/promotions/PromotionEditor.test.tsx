import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { initI18n } from "../../i18n";
import { product, renderAt } from "../products/testUtils";
import { PromotionEditor } from "./PromotionEditor";
import { promotion } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

let current = promotion();
let failSave: ApiError | null = null;

beforeAll(() => initI18n("en"));
beforeEach(() => {
  current = promotion();
  failSave = null;
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: ApiInit) => {
    if (path === "/api/categories") return [{ id: "c1", parent_id: null, name: { en: "Dairy" } }];
    if (path === "/api/products/search") return { items: [product()], next_cursor: null };
    if (path.endsWith("/end")) return promotion({ status: "ended" });
    if (path.endsWith("/cancel")) return promotion({ status: "cancelled" });
    if (init?.method && failSave) throw failSave;
    return current;
  });
});

const routes = (
  <>
    <Route path="/promotions/new" element={<PromotionEditor />} />
    <Route path="/promotions/:id" element={<PromotionEditor />} />
  </>
);
const show = (path = "/promotions/new") => renderAt(path, routes, ["catalogue.view", "promotions.manage"]);
const kind = (value: string) => userEvent.selectOptions(screen.getByLabelText("Kind"), value);
const VALUE_LABELS = ["Percent off", "Amount off", "Price", "Quantity (X)", "Free or discounted (Y)", "Minimum spend"];
const shown = () => VALUE_LABELS.filter((l) => screen.queryByLabelText(l));
const saveCalls = () => mocked.mock.calls.filter(
  ([path, init]) => path !== "/api/products/search" && (init as ApiInit | undefined)?.method);

describe("PromotionEditor", () => {
  it("shows only the fields of the chosen kind", async () => {
    show();
    expect(shown()).toEqual(["Percent off"]);
    await kind("amount_off");
    expect(shown()).toEqual(["Amount off"]);
    await kind("fixed_price");
    expect(shown()).toEqual(["Price"]);
    await kind("x_for_price");
    expect(shown()).toEqual(["Price", "Quantity (X)"]);
    await kind("buy_x_get_y");
    expect(shown()).toEqual(["Percent off", "Quantity (X)", "Free or discounted (Y)"]);
    expect(screen.getByLabelText("Add a product")).toBeInTheDocument();
    await kind("basket_threshold");
    expect(shown()).toEqual(["Percent off", "Amount off", "Minimum spend"]);
    expect(screen.queryByLabelText("Add a product")).toBeNull();
    expect(screen.queryByLabelText("Add a category")).toBeNull();
  });

  it("enables stackable only for percent off, and drops it when the kind changes", async () => {
    show();
    const stackable = screen.getByLabelText("Can be combined with other promotions");
    expect(stackable).toBeEnabled();
    await userEvent.click(stackable);
    await kind("amount_off");
    expect(stackable).toBeDisabled();
    expect(stackable).not.toBeChecked();
    for (const k of ["fixed_price", "x_for_price", "buy_x_get_y", "basket_threshold"]) {
      await kind(k);
      expect(stackable).toBeDisabled();
    }
  });

  it("sends integer minor units, targets and store-time instants", async () => {
    show();
    await userEvent.type(screen.getByLabelText("Name (en)"), "Milk deal");
    await kind("x_for_price");
    await userEvent.type(screen.getByLabelText("Quantity (X)"), "3");
    await userEvent.type(screen.getByLabelText("Price"), "5.00");
    await userEvent.type(screen.getByLabelText("Add a product"), "milk");
    await userEvent.click(await screen.findByRole("button", { name: /MILK1/ }));
    await userEvent.selectOptions(await screen.findByLabelText("Add a category"), "c1");
    await userEvent.type(screen.getByLabelText("Ends"), "2099-02-01T10:30");
    await userEvent.click(screen.getByRole("button", { name: "Create promotion" }));
    await waitFor(() => expect(saveCalls()).toHaveLength(1));
    const [path, init] = saveCalls()[0] as [string, ApiInit];
    expect(path).toBe("/api/promotions");
    expect(init.method).toBe("POST");
    expect(init.json).toEqual({
      name: { en: "Milk deal" }, kind: "x_for_price", priority: 0, stackable: false, members_only: false,
      starts_at: null, ends_at: "2099-02-01T10:30:00+00:00", x: 3, price_minor: 500,
      product_ids: ["p1"], category_ids: ["c1"],
    });
  });

  it.each(["", "0", "10000"])("shows x_invalid on Y when X is fine and Y is %j", async (y) => {
    failSave = new ApiError(422, "x_invalid", "nope");
    show();
    await kind("buy_x_get_y");
    await userEvent.type(screen.getByLabelText("Quantity (X)"), "2");
    if (y) await userEvent.type(screen.getByLabelText("Free or discounted (Y)"), y);
    await userEvent.type(screen.getByLabelText("Ends"), "2099-02-01T10:30");
    await userEvent.click(screen.getByRole("button", { name: "Create promotion" }));
    await waitFor(() => expect(screen.getByLabelText("Free or discounted (Y)")).toHaveAttribute("aria-invalid", "true"));
    expect(screen.getByLabelText("Quantity (X)")).not.toHaveAttribute("aria-invalid");
  });

  it.each([
    ["Save promotion", "upcoming", "Save promotion"],
    ["Cancel promotion", "upcoming", "Cancel promotion"],
    ["End now", "active", "End now"],
  ])("clears the preview result but keeps the basket after %s", async (_, status, action) => {
    current = promotion({ status });
    const preview = {
      lines: [], applied: [], subtotal_minor: 600, discount_minor: 100, amount_minor: 500, tax_minor: 0, total_minor: 500,
    };
    const base = mocked.getMockImplementation()!;
    mocked.mockImplementation(async (path: string, init?: ApiInit) =>
      path === "/api/promotions/preview" ? preview : base(path, init));
    show("/promotions/pr1");
    await userEvent.type(await screen.findByLabelText("Add a product to the preview"), "milk");
    await userEvent.click(await screen.findByRole("button", { name: /MILK1/ }));
    await userEvent.click(screen.getByRole("button", { name: "Calculate" }));
    expect(await screen.findByText("You save")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: action }));
    const dialog = screen.queryByRole("dialog");
    if (dialog) await userEvent.click(within(dialog).getByRole("button", { name: action }));
    await waitFor(() => expect(screen.queryByText("You save")).toBeNull());
    expect(screen.getByLabelText("Quantity of Milk")).toHaveValue("1");
  });

  it("shows a 422 x_invalid on the X field", async () => {
    failSave = new ApiError(422, "x_invalid", "nope");
    show();
    await kind("x_for_price");
    await userEvent.type(screen.getByLabelText("Quantity (X)"), "1");
    await userEvent.type(screen.getByLabelText("Ends"), "2099-02-01T10:30");
    await userEvent.click(screen.getByRole("button", { name: "Create promotion" }));
    await waitFor(() => expect(screen.getByLabelText("Quantity (X)")).toHaveAttribute("aria-invalid", "true"));
    expect(screen.getByLabelText("Quantity (X)")).toHaveAccessibleDescription(/quantities are not valid/);
    expect(screen.getByLabelText("Price")).not.toHaveAttribute("aria-invalid");
  });

  it.each([
    ["starts_in_past", null, "Starts"],
    ["period_invalid", null, "Ends"],
    ["datetime_invalid", { field: "ends_at" }, "Ends"],
    ["priority_invalid", null, "Priority"],
    ["field_not_allowed", { field: "percent_bp" }, "Percent off"],
    ["missing_default_locale_name", null, "Name (en)"],
    ["value_missing", null, "Percent off"],
  ])("shows %s on its field", async (code, details, label) => {
    failSave = new ApiError(422, code, "server words", details);
    show();
    await userEvent.type(screen.getByLabelText("Ends"), "2099-02-01T10:30");
    await userEvent.click(screen.getByRole("button", { name: "Create promotion" }));
    await waitFor(() => expect(screen.getByLabelText(label)).toHaveAttribute("aria-invalid", "true"));
    expect(screen.queryByText("server words")).toBeNull();
  });

  it("refuses an amount it cannot read without calling the server", async () => {
    show();
    await kind("amount_off");
    await userEvent.type(screen.getByLabelText("Amount off"), "1,50");
    await userEvent.type(screen.getByLabelText("Ends"), "2099-02-01T10:30");
    await userEvent.click(screen.getByRole("button", { name: "Create promotion" }));
    expect(screen.getByLabelText("Amount off")).toHaveAttribute("aria-invalid", "true");
    expect(saveCalls()).toHaveLength(0);
  });

  it("edits an upcoming promotion with PUT, keeping untouched times exactly", async () => {
    current = promotion({ starts_at: "2099-01-01T00:00:30Z" });
    show("/promotions/pr1");
    expect(await screen.findByLabelText("Price")).toHaveValue("5.00");
    expect(screen.getByLabelText("Starts")).toHaveValue("2099-01-01T00:00");
    await userEvent.click(screen.getByRole("button", { name: "Save promotion" }));
    await waitFor(() => expect(saveCalls()).toHaveLength(1));
    const [path, init] = saveCalls()[0] as [string, ApiInit];
    expect(path).toBe("/api/promotions/pr1");
    expect(init.method).toBe("PUT");
    expect(init.json).toMatchObject({ starts_at: "2099-01-01T00:00:30Z", x: 3, price_minor: 500, product_ids: ["p1"] });
  });

  it("cancels an upcoming promotion after confirming", async () => {
    show("/promotions/pr1");
    await userEvent.click(await screen.findByRole("button", { name: "Cancel promotion" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel promotion" }));
    await waitFor(() => expect(saveCalls()[0][0]).toBe("/api/promotions/pr1/cancel"));
  });

  it("is read-only after the start and offers End now", async () => {
    current = promotion({ status: "active", starts_at: "2000-01-01T00:00:00Z" });
    show("/promotions/pr1");
    expect(await screen.findByLabelText("Price")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save promotion" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Cancel promotion" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "End now" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "End now" }));
    await waitFor(() => expect(saveCalls()[0][0]).toBe("/api/promotions/pr1/end"));
  });

  it("offers no changes on an ended promotion", async () => {
    current = promotion({ status: "ended", starts_at: "2000-01-01T00:00:00Z" });
    show("/promotions/pr1");
    expect(await screen.findByLabelText("Price")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "End now" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save promotion" })).toBeNull();
  });
});
