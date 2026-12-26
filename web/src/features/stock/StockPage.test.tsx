import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, useLocation } from "react-router-dom";
import { ApiError } from "../../api/client";
import { clearSessionKeys } from "../../app/clearKeys";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { stockAdjustKeys } from "./stockAdjustKey";
import { StockPage } from "./StockPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const rice = { product_id: "p1", sku: "RICE", name: "Rice", unit_type: "weight", unit: "g", quantity: 12500, avg_cost_micro: null, value_minor: null };
const milk = { product_id: "p2", sku: "MILK1", name: "Milk", unit_type: "each", unit: "piece", quantity: -3, avg_cost_micro: null, value_minor: null };
const movement = {
  id: "m1", product_id: "p1", movement_type: "received", quantity_delta: 5000, reason: "Delivery <b>x</b>",
  reference_type: null, reference_id: null, created_by: "u-123", created_by_username: "mona", occurred_at: "2026-12-20T09:30:00Z",
  unit_cost_micro: null,
};

beforeEach(() => {
  stockAdjustKeys.clear();
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path.startsWith("/api/stock/adjustments")) return { ...movement, id: "m2" };
    if (path.includes("/movements")) return { items: [movement], next_cursor: null };
    if (path.startsWith("/api/stock")) return { items: [rice, milk], next_cursor: null };
    throw new Error(`unexpected ${path} ${init?.method}`);
  });
});

const routes = <Route path="/stock" element={<StockPage />} />;
const CLERK = ["stock.view", "stock.record_waste"];
const MANAGER = [...CLERK, "stock.adjust"];

describe("StockPage", () => {
  it("formats quantities and highlights negatives", async () => {
    renderAt("/stock", routes, ["stock.view"]);
    await screen.findByText("RICE");
    const rows = screen.getAllByRole("row");
    expect(within(rows[1]).getByText("12.500 kg")).toBeInTheDocument();
    expect(within(rows[2]).getByText("-3")).toHaveClass("qty--negative");
    expect(within(rows[1]).getByText("12.500 kg")).not.toHaveClass("qty--negative");
  });

  it("says that a product is being counted instead of its quantities", async () => {
    mocked.mockImplementation(async (path: string) =>
      path.includes("/movements")
        ? { items: [{ ...movement, quantity_delta: null }], next_cursor: null, being_counted: true }
        : { items: [{ ...milk, quantity: null, being_counted: true }], next_cursor: null },
    );
    renderAt("/stock", routes, ["stock.view"]);
    await userEvent.click(await screen.findByRole("button", { name: "MILK1" }));
    const dialog = await screen.findByRole("region", { name: /MILK1/ });
    expect(await within(dialog).findByText("Being counted")).toBeInTheDocument();
    expect(within(screen.getAllByRole("table")[0]).getByText("Being counted")).toBeInTheDocument();
  });

  describe("costs", () => {
    const COSTS = ["stock.view", "costs.view"];
    const priced = [{ ...rice, avg_cost_micro: 280_000, value_minor: 3500 }, { ...milk, quantity: 4, avg_cost_micro: 50_500_000, value_minor: 202 }];
    const pages = (...all: { items: unknown[]; next_cursor: string | null }[]) =>
      mocked.mockImplementation(async (path: string) => {
        if (path.includes("/movements")) return { items: [{ ...movement, unit_cost_micro: 280_000 }], next_cursor: null };
        return all[path.includes("cursor=") ? 1 : 0];
      });

    it("shows the average cost, the value and their total", async () => {
      pages({ items: priced, next_cursor: null });
      renderAt("/stock", routes, COSTS);
      const [, riceRow, milkRow] = await screen.findAllByRole("row");
      expect(riceRow).toHaveTextContent("$2.80 per kg");
      expect(riceRow).toHaveTextContent("$35.00");
      expect(milkRow).toHaveTextContent("$0.505");
      expect(screen.getByText("Value of these 2 products: $37.02")).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "RICE" }));
      const drawer = await screen.findByRole("region", { name: /RICE/ });
      expect(await within(drawer).findByText("$2.80 per kg")).toBeInTheDocument();
    });

    it("never shows a total of a part: not of one page, and not with an unknown value", async () => {
      pages({ items: priced, next_cursor: "c" }, { items: [{ ...milk, product_id: "p3", sku: "X", quantity: 3 }], next_cursor: null });
      renderAt("/stock", routes, COSTS);
      expect(await screen.findByText(/shows once the whole list is loaded/)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Load more" }));
      expect(await screen.findByText("No total: the value of 1 product is not known.")).toBeInTheDocument();
      expect(screen.queryByText(/Value of these/)).toBeNull();
    });

    it("has no cost columns without costs.view", async () => {
      renderAt("/stock", routes, ["stock.view"]);
      await screen.findByText("RICE");
      expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["SKU", "Name", "Quantity"]);
      expect(screen.queryByText(/total/i)).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "RICE" }));
      await screen.findByText("Delivery <b>x</b>");
      expect(screen.queryByRole("columnheader", { name: "Unit cost" })).toBeNull();
    });
  });

  it("offers to count what is below zero, as soon as there is a page for it", async () => {
    const opens = vi.fn((_can: unknown, to: string) => to === "/stock/counts");
    renderAt("/stock", <Route path="/stock" element={<StockPage opens={opens} />} />, ["stock.view", "stock_counts.count"]);
    await screen.findByText("RICE");
    expect(screen.queryByRole("link", { name: "Count these" })).toBeNull();
    await userEvent.click(screen.getByLabelText("Negative only"));
    expect(await screen.findByRole("link", { name: "Count these" })).toHaveAttribute("href", "/stock/counts/new?scope=negative");
  });

  it("without a page for counts nothing leads there", async () => {
    renderAt("/stock", routes, ["stock.view", "stock_counts.count"]);
    await userEvent.click(await screen.findByLabelText("Negative only"));
    await screen.findByText("RICE");
    expect(screen.queryByRole("link", { name: "Count these" })).toBeNull();
  });

  it.each([
    [{ movement_type: "count_correction", reference_type: "stock_count" }, "Stock count"],
    [{ movement_type: "count_correction", reference_type: "stock_count", offsets_count: true }, "Stock count adjusted: its delivery was corrected later"],
    [{ movement_type: "count_correction", reference_type: null }, "Count correction"],
    [{ movement_type: "receipt_correction", reference_type: "goods_receipt" }, "Delivery corrected"],
    [{ movement_type: "receipt_correction", reference_type: "supplier_return" }, "Return to supplier taken back"],
    [{ movement_type: "supplier_return", reference_type: "supplier_return" }, "Supplier return"],
  ])("says what a movement was: %o", async (over, text) => {
    mocked.mockImplementation(async (path: string) =>
      path.includes("/movements") ? { items: [{ ...movement, ...over }], next_cursor: null } : { items: [rice], next_cursor: null });
    renderAt("/stock", routes, ["stock.view"]);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    const drawer = await screen.findByRole("region", { name: /RICE/ });
    expect(await within(drawer).findByText(text)).toBeInTheDocument();
  });

  it("adds negative_only=true when the toggle is on", async () => {
    renderAt("/stock", routes, ["stock.view"]);
    await screen.findByText("RICE");
    expect(String(mocked.mock.calls[0][0])).not.toContain("negative_only");
    await userEvent.click(screen.getByLabelText("Negative only"));
    await waitFor(() => expect(String(mocked.mock.lastCall![0])).toContain("negative_only=true"));
  });

  it("opens the movements drawer, rendering reasons as text", async () => {
    renderAt("/stock", routes, ["stock.view"]);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    const dialog = await screen.findByRole("region", { name: /RICE/ });
    await within(dialog).findByText("Delivery <b>x</b>");
    expect(within(dialog).getByText("Received")).toBeInTheDocument();
    expect(within(dialog).getByText("mona")).toHaveAttribute("dir", "auto");
    expect(within(dialog).queryByText("u-123")).toBeNull();
    expect(within(dialog).getByText("+5.000 kg")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Record adjustment" })).toBeNull();
    await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("region", { name: /RICE/ })).toBeNull();
    expect(screen.getByRole("button", { name: "RICE" })).toHaveFocus();
  });

  it("returns focus to the opener when Escape closes the drawer", async () => {
    renderAt("/stock", routes, ["stock.view"]);
    await userEvent.click(await screen.findByRole("button", { name: "MILK1" }));
    await screen.findByRole("region", { name: /MILK1/ });
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("region", { name: /MILK1/ })).toBeNull();
    expect(screen.getByRole("button", { name: "MILK1" })).toHaveFocus();
  });

  it("leaves damaged and expired goods to the waste page, with the product along", async () => {
    const Waste = () => <p>{JSON.stringify(useLocation().state)}</p>;
    const view = renderAt("/stock", <>{routes}<Route path="/stock/waste" element={<Waste />} /></>, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    expect(screen.queryByRole("form", { name: "Record adjustment" })).toBeNull(); // nothing else is for a clerk
    await userEvent.click(await screen.findByRole("link", { name: "Record waste" }));
    expect(screen.getByText('{"product":{"id":"p1","sku":"RICE","name":{"en":"Rice"},"unit_type":"weight"}}')).toBeInTheDocument();
    view.unmount();
    renderAt("/stock", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    const options = within(await screen.findByLabelText("Type")).getAllByRole("option").map((o) => (o as HTMLOptionElement).value);
    expect(options).toEqual(["unknown_loss", "count_correction", "opening_balance"]);
  });

  it("posts 1.25 kg of lost weight stock as -1250 grams", async () => {
    renderAt("/stock", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    await userEvent.selectOptions(await screen.findByLabelText("Type"), "unknown_loss");
    await userEvent.type(screen.getByLabelText("Quantity (kg)"), "1.25");
    await userEvent.type(screen.getByLabelText("Reason"), "Dropped");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    await waitFor(() => expect(mocked.mock.calls.some((c) => c[0] === "/api/stock/adjustments")).toBe(true));
    const call = mocked.mock.calls.find((c) => c[0] === "/api/stock/adjustments")!;
    expect((call[1] as { method: string }).method).toBe("POST");
    expect((call[1] as { json: unknown }).json).toEqual({
      product_id: "p1", movement_type: "unknown_loss", quantity_delta: -1250, reason: "Dropped",
      idempotency_key: expect.stringMatching(/^[0-9a-f-]{36}$/),
    });
  });

  describe("the key of an adjustment", () => {
    /** Answers to the adjustments, in order; then the usual one. */
    function answering(...answers: (() => Promise<unknown>)[]) {
      const usual = mocked.getMockImplementation()!;
      mocked.mockImplementation((path: string, init?: object) => {
        const next = path === "/api/stock/adjustments" ? answers.shift() : undefined;
        return next ? next() : usual(path, init);
      });
    }
    const sent = () =>
      mocked.mock.calls
        .filter((c) => c[0] === "/api/stock/adjustments")
        .map((c) => (c[1] as { json: { idempotency_key: string } }).json.idempotency_key);
    const save = () => userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    async function fill() {
      await userEvent.click(await screen.findByRole("button", { name: "MILK1" }));
      await userEvent.type(await screen.findByLabelText("Quantity"), "2");
      await userEvent.type(screen.getByLabelText("Reason"), "Dropped");
    }

    it("stays the same after no answer, also when the form was closed and the user changed", async () => {
      const offline = () => Promise.reject(new ApiError(0, "network", "offline"));
      answering(offline, offline);
      const view = renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      expect(await screen.findByRole("alert")).toHaveTextContent("it will not be recorded twice");
      expect(screen.getByLabelText("Reason")).toHaveValue("Dropped");
      expect(screen.getByLabelText("Reason")).toBeDisabled(); // another entry would be another adjustment
      await save();
      await waitFor(() => expect(sent()).toHaveLength(2));
      await screen.findByRole("alert");
      view.unmount();
      clearSessionKeys();
      renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      await screen.findByText("Adjustment recorded");
      expect(sent()).toHaveLength(3);
      expect(new Set(sent()).size).toBe(1);
      // answered: the same entry is now another adjustment
      await userEvent.type(screen.getByLabelText("Quantity"), "2");
      await userEvent.type(screen.getByLabelText("Reason"), "Dropped");
      await save();
      await waitFor(() => expect(sent()).toHaveLength(4));
      expect(sent()[3]).not.toBe(sent()[0]);
    });

    it("stays the same when a retry is refused, since the first may have been recorded", async () => {
      answering(
        () => Promise.reject(new ApiError(0, "network", "offline")),
        () => Promise.reject(new ApiError(401, "not_authenticated", "signed out")),
      );
      renderAt("/stock", routes, MANAGER);
      await fill();
      for (let i = 1; i <= 3; i++) {
        await save();
        await waitFor(() => expect(sent()).toHaveLength(i));
        await screen.findByRole(i < 3 ? "alert" : "status");
      }
      expect(new Set(sent()).size).toBe(1);
    });

    it("stays the same when the user signs out while it is being sent", async () => {
      answering(() => new Promise(() => {}));
      const view = renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      await waitFor(() => expect(sent()).toHaveLength(1));
      view.unmount();
      clearSessionKeys();
      renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      await waitFor(() => expect(sent()).toHaveLength(2));
      expect(sent()[1]).toBe(sent()[0]);
    });

    it("a retry has the same key though the first request is answered meanwhile, elsewhere", async () => {
      let answer = (_: unknown) => {};
      answering(() => new Promise((r) => (answer = r)), () => Promise.reject(new ApiError(500, "internal_error", "x")));
      const first = renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      await waitFor(() => expect(sent()).toHaveLength(1));
      first.unmount();
      clearSessionKeys();
      renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      await screen.findByText(/it will not be recorded twice/); // a 500 is no answer either
      await act(async () => answer({ ...movement, replayed_at: null }));
      await save();
      await waitFor(() => expect(sent()).toHaveLength(3));
      expect(new Set(sent()).size).toBe(1);
    });

    it("says that a repeated adjustment was already recorded", async () => {
      answering(async () => ({ ...movement, replayed_at: "2026-12-20T09:30:00Z" }));
      renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      expect(await screen.findByRole("status")).toHaveTextContent(/Already recorded at Dec 20, 2026, 9:30.AM; nothing new was recorded/);
      expect(screen.queryByText("Adjustment recorded")).toBeNull();
    });

    it("is dropped when the server refuses", async () => {
      answering(() => Promise.reject(new ApiError(422, "invalid_delta", "no")));
      renderAt("/stock", routes, MANAGER);
      await fill();
      await save();
      await screen.findByRole("alert");
      await save();
      await screen.findByText("Adjustment recorded");
      expect(sent()).toHaveLength(2);
      expect(sent()[1]).not.toBe(sent()[0]);
    });
  });

  it("shows inline errors and does not post an invalid quantity", async () => {
    renderAt("/stock", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    await userEvent.type(await screen.findByLabelText("Quantity (kg)"), "1.2345");
    await userEvent.type(screen.getByLabelText("Reason"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    expect(await screen.findByText("Use at most 3 decimal places")).toBeInTheDocument();
    expect(mocked.mock.calls.some((c) => c[0] === "/api/stock/adjustments")).toBe(false);
  });

  it("explains that the sign is set by the movement type", async () => {
    renderAt("/stock", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "MILK1" }));
    await userEvent.type(await screen.findByLabelText("Quantity"), "-2");
    await userEvent.type(screen.getByLabelText("Reason"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    expect(await screen.findByText("The movement type sets the sign; enter the amount without + or -")).toBeInTheDocument();
  });

  it("requires a reason", async () => {
    renderAt("/stock", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "MILK1" }));
    await userEvent.type(await screen.findByLabelText("Quantity"), "2");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    expect(await screen.findByText("A reason is required")).toBeInTheDocument();
    expect(mocked.mock.calls.some((c) => c[0] === "/api/stock/adjustments")).toBe(false);
  });
});
