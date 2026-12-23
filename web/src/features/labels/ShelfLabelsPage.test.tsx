import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt, STORE } from "../products/testUtils";
import { ShelfLabelsPage } from "./ShelfLabelsPage";
import { label } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const A = label({ product_id: "p1", sku: "A1", name: "Apples", content_hash: "1".repeat(64) });
const B = label({ product_id: "p2", sku: "B2", name: "Bread", content_hash: "2".repeat(64) });

type Call = [string, (RequestInit & { json?: any }) | undefined];
const posts = (path: string) => (mocked.mock.calls as Call[]).filter(([p, i]) => p === path && i?.method === "POST");
let print: ReturnType<typeof vi.fn>;
let settingsError: ApiError | null;

beforeAll(() => initI18n("en"));
beforeEach(() => {
  settingsError = null;
  print = vi.fn();
  vi.stubGlobal("print", print);
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: { method?: string; json?: any }) => {
    if (path === "/api/settings/checkout") {
      if (settingsError) throw settingsError;
      return { shelf_label_sheet: "a4_3x7" };
    }
    if (path === "/api/categories") return [{ id: "c1", parent_id: null, name: { en: "Food" } }];
    if (path.startsWith("/api/shelf-labels/out-of-date")) return { items: [A, B], next_cursor: null };
    if (path === "/api/shelf-labels/content") return [A, B].filter((l) => init!.json.product_ids.includes(l.product_id));
    if (path === "/api/shelf-labels/printed") return { count: init!.json.items.length };
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  window.dispatchEvent(new Event("afterprint"));
  vi.unstubAllGlobals();
});

const show = (permissions = ["catalogue.view", "catalogue.edit"]) =>
  renderAt("/labels/shelf", <Route path="/labels/shelf" element={<ShelfLabelsPage />} />, permissions, {
    me: { id: "u1", username: "m", display_name: "Mona", role: "manager", permissions, store: { ...STORE, timezone: "Asia/Baghdad", business_day_cutoff: "04:00" } },
  });
const outOfDate = () => mocked.mock.calls.map(([p]) => p).filter((p) => p.startsWith("/api/shelf-labels/out-of-date"));
const printButton = () => screen.getByRole("button", { name: /^Print/ });
const markButton = () => screen.queryByRole("button", { name: /as printed/ });

describe("ShelfLabelsPage", () => {
  it("lets the server choose the date until one is picked, then asks for that day's opening", async () => {
    show();
    await screen.findByText("Apples");
    expect(outOfDate()[0]).toBe("/api/shelf-labels/out-of-date");
    fireEvent.change(screen.getByLabelText("Prices on"), { target: { value: "2099-01-01" } });
    await waitFor(() => expect(outOfDate().at(-1)).toContain("at=2099-01-01T04%3A00%3A00%2B03%3A00"));
    await userEvent.selectOptions(screen.getByLabelText("Category"), "c1");
    await waitFor(() => expect(outOfDate().at(-1)).toContain("category_id=c1"));
    await userEvent.click(await screen.findByRole("checkbox", { name: /Apples/ }));
    await userEvent.click(printButton());
    await waitFor(() => expect(posts("/api/shelf-labels/content")).toHaveLength(1));
    expect(posts("/api/shelf-labels/content")[0][1]!.json).toEqual({ product_ids: ["p1"], at: "2099-01-01T04:00:00+03:00" });
  });

  it("prints the picked labels on the shop's sheet, and marking them sends their hashes", async () => {
    let printed = "";
    print.mockImplementation(() => {
      printed = document.getElementById("labels-print-root")!.innerHTML;
      expect(document.body).toHaveClass("printing-labels");
    });
    show();
    await userEvent.click(await screen.findByRole("checkbox", { name: /Apples/ }));
    await userEvent.click(screen.getByRole("checkbox", { name: /Bread/ }));
    expect(markButton()).toBeNull();
    await userEvent.click(printButton());
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(printed).toContain("Apples");
    expect(printed).toContain("42.4mm"); // the 3 x 7 sheet from the settings
    expect(posts("/api/shelf-labels/printed")).toHaveLength(0);
    await userEvent.click(await screen.findByRole("button", { name: "Mark 2 labels as printed" }));
    await waitFor(() => expect(posts("/api/shelf-labels/printed")).toHaveLength(1));
    expect(posts("/api/shelf-labels/printed")[0][1]!.json).toEqual({
      items: [{ product_id: "p1", content_hash: A.content_hash }, { product_id: "p2", content_hash: B.content_hash }],
    });
    expect(await screen.findByRole("status")).toHaveTextContent("2");
    expect(markButton()).toBeNull();
  });

  it("offers nothing to mark when printing fails", async () => {
    print.mockImplementation(() => {
      throw new Error("no printer");
    });
    show();
    await userEvent.click(await screen.findByRole("checkbox", { name: /Apples/ }));
    await userEvent.click(printButton());
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(markButton()).toBeNull();
  });

  it("selects everything shown and hides marking without catalogue.edit", async () => {
    show(["catalogue.view"]);
    await userEvent.click(await screen.findByRole("checkbox", { name: "Select all shown" }));
    await userEvent.click(screen.getByRole("button", { name: "Print 2 labels" }));
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(markButton()).toBeNull();
  });

  it("asks which sheet when the shop's setting cannot be read", async () => {
    settingsError = new ApiError(403, "forbidden", "no");
    let printed = "";
    print.mockImplementation(() => {
      printed = document.getElementById("labels-print-root")!.innerHTML;
    });
    show();
    await userEvent.selectOptions(await screen.findByLabelText("Shelf label sheet"), "a4_4x10");
    await userEvent.click(await screen.findByRole("checkbox", { name: /Apples/ }));
    await userEvent.click(printButton());
    await waitFor(() => expect(printed).toContain("25.4mm"));
  });
});
