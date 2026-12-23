import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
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
let listSheet: string;
let contentSheet: string;
/** When set, the content and printed requests wait until it is called. */
let release: (() => void) | null;
let hold: Promise<void> | null;
const holdRequests = () => {
  hold = new Promise<void>((resolve) => (release = resolve));
};

beforeAll(() => initI18n("en"));
beforeEach(() => {
  listSheet = contentSheet = "a4_3x7";
  hold = release = null;
  print = vi.fn();
  vi.stubGlobal("print", print);
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: { method?: string; json?: any }) => {
    if (path === "/api/categories") return [{ id: "c1", parent_id: null, name: { en: "Food" } }];
    if (path.startsWith("/api/shelf-labels/out-of-date")) return { sheet: listSheet, items: [A, B], next_cursor: null };
    if (path === "/api/shelf-labels/content") {
      await hold;
      return { sheet: contentSheet, labels: [A, B].filter((l) => init!.json.product_ids.includes(l.product_id)) };
    }
    if (path === "/api/shelf-labels/printed") {
      await hold;
      return { count: init!.json.items.length };
    }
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

  it("bounds the start label by the sheet the list names, without reading the settings", async () => {
    listSheet = "a4_2x7";
    show();
    await screen.findByText("Apples");
    const start = screen.getByLabelText("Start at label");
    await userEvent.click(screen.getByRole("checkbox", { name: /Apples/ }));
    fireEvent.change(start, { target: { value: "15" } });
    expect(start).toHaveAttribute("aria-invalid", "true");
    expect(printButton()).toBeDisabled();
    fireEvent.change(start, { target: { value: "14" } });
    expect(printButton()).toBeEnabled();
    expect(mocked.mock.calls.some(([p]) => p.startsWith("/api/settings"))).toBe(false);
  });

  it("does not print when the start label is beyond the sheet of the content", async () => {
    contentSheet = "a4_2x7";
    show();
    await userEvent.click(await screen.findByRole("checkbox", { name: /Apples/ }));
    fireEvent.change(screen.getByLabelText("Start at label"), { target: { value: "20" } });
    await userEvent.click(printButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("from 1 to 14");
    expect(print).not.toHaveBeenCalled();
    expect(markButton()).toBeNull();
  });

  it("keeps the start label as it was when Print was pressed", async () => {
    let printed = "";
    print.mockImplementation(() => {
      printed = document.getElementById("labels-print-root")!.innerHTML;
    });
    holdRequests();
    show();
    await userEvent.click(await screen.findByRole("checkbox", { name: /Apples/ }));
    const start = screen.getByLabelText("Start at label");
    fireEvent.change(start, { target: { value: "3" } });
    await userEvent.click(printButton());
    expect(start).toBeDisabled();
    release!();
    await waitFor(() => expect(print).toHaveBeenCalled());
    expect(printed.match(/label-cell/g)).toHaveLength(3);
  });

  it("marking removes only the marked labels from the selection, and Print waits for it", async () => {
    show();
    await userEvent.click(await screen.findByRole("checkbox", { name: /Apples/ }));
    await userEvent.click(printButton());
    const mark = await screen.findByRole("button", { name: "Mark 1 label as printed" });
    await userEvent.click(screen.getByRole("checkbox", { name: /Bread/ })); // picked after printing
    holdRequests();
    await userEvent.click(mark);
    expect(printButton()).toBeDisabled();
    release!();
    await screen.findByRole("status");
    expect(screen.getByRole("checkbox", { name: /Apples/ })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Bread/ })).toBeChecked();
    expect(printButton()).toHaveTextContent("Print 1 label");
    expect(printButton()).toBeEnabled();
  });
});
