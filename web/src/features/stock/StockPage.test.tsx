import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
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

describe("StockPage", () => {
  it("formats quantities and highlights negatives", async () => {
    renderAt("/stock", routes, ["stock.view"]);
    await screen.findByText("RICE");
    const rows = screen.getAllByRole("row");
    expect(within(rows[1]).getByText("12.500 kg")).toBeInTheDocument();
    expect(within(rows[2]).getByText("-3")).toHaveClass("qty--negative");
    expect(within(rows[1]).getByText("12.500 kg")).not.toHaveClass("qty--negative");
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

  it("offers a stock clerk only damaged and expired", async () => {
    renderAt("/stock", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    const select = await screen.findByLabelText("Type");
    const options = within(select).getAllByRole("option").map((o) => (o as HTMLOptionElement).value);
    expect(options).toEqual(["damaged", "expired"]);
  });

  it("posts 1.25 kg of damaged weight stock as -1250 grams", async () => {
    renderAt("/stock", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    await userEvent.selectOptions(await screen.findByLabelText("Type"), "damaged");
    await userEvent.type(screen.getByLabelText("Quantity (kg)"), "1.25");
    await userEvent.type(screen.getByLabelText("Reason"), "Dropped");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    await waitFor(() => expect(mocked.mock.calls.some((c) => c[0] === "/api/stock/adjustments")).toBe(true));
    const call = mocked.mock.calls.find((c) => c[0] === "/api/stock/adjustments")!;
    expect((call[1] as { method: string }).method).toBe("POST");
    expect((call[1] as { json: unknown }).json).toEqual({
      product_id: "p1", movement_type: "damaged", quantity_delta: -1250, reason: "Dropped",
    });
  });

  it("shows inline errors and does not post an invalid quantity", async () => {
    renderAt("/stock", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "RICE" }));
    await userEvent.type(await screen.findByLabelText("Quantity (kg)"), "1.2345");
    await userEvent.type(screen.getByLabelText("Reason"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    expect(await screen.findByText("Use at most 3 decimal places")).toBeInTheDocument();
    expect(mocked.mock.calls.some((c) => c[0] === "/api/stock/adjustments")).toBe(false);
  });

  it("explains that the sign is set by the movement type", async () => {
    renderAt("/stock", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "MILK1" }));
    await userEvent.type(await screen.findByLabelText("Quantity"), "-2");
    await userEvent.type(screen.getByLabelText("Reason"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    expect(await screen.findByText("The movement type sets the sign; enter the amount without + or -")).toBeInTheDocument();
  });

  it("requires a reason", async () => {
    renderAt("/stock", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "MILK1" }));
    await userEvent.type(await screen.findByLabelText("Quantity"), "2");
    await userEvent.click(screen.getByRole("button", { name: "Record adjustment" }));
    expect(await screen.findByText("A reason is required")).toBeInTheDocument();
    expect(mocked.mock.calls.some((c) => c[0] === "/api/stock/adjustments")).toBe(false);
  });
});
