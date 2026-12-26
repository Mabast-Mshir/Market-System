import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { Route } from "react-router-dom";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type ApiInit } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt, STORE } from "../products/testUtils";
import { countKeys } from "./countKeys";
import { CountListPage } from "./CountListPage";
import { CountPage } from "./CountPage";
import { CountSheet } from "./CountSheet";
import { NewCountPage } from "./NewCountPage";
import { count, entry, reviewLine } from "./testData";
import type { Count, ReviewLine, ReviewTotals } from "./types";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const totalsOf = (over: Partial<ReviewTotals> = {}): ReviewTotals => ({ products: 3, different: 2, without_cost: 0, surplus_minor: 400, missing_minor: -150, ...over });
let stored: Count;
let lines: ReviewLine[];
let totals: ReviewTotals;
let uncounted: { count: number; pieces: number; grams: number; set_aside: number; items: object[]; next_cursor: string | null };
let aside: { count: number; items: object[]; next_cursor: string | null };
type Extra = (path: string, init: ApiInit) => unknown;
let extra: Extra;

beforeAll(() => initI18n("en"));
beforeEach(() => {
  stored = count({ status: "review", version: 4 });
  lines = [reviewLine(), reviewLine({ product_id: "p3", sku: "YOG1", name: { en: "Yogurt" }, counted: 9, expected: 5, difference: 4, value_minor: 400, records_changed: -90 }), reviewLine({ product_id: "p4", sku: "SOAP1", name: { en: "Soap" }, counted: 5, expected: 5, difference: 0, value_minor: 0 })];
  totals = totalsOf();
  const left = { product_id: "p5", sku: "TEA1", name: { en: "Tea" }, unit_type: "each", status: "active", quantity: 40, unit_cost_micro: null, value_minor: 800 };
  uncounted = { count: 57, pieces: 1200, grams: 3500, set_aside: 1, items: [left], next_cursor: "more" };
  aside = { count: 1, items: [{ ...left, product_id: "p6", name: { en: "Bread" }, why: "counted", other_count: "SC-000009" }], next_cursor: null };
  extra = () => undefined;
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    if (path === "/api/stock-counts/c1") return stored as never;
    if (path.startsWith("/api/stock-counts/c1/review")) return { totals, items: lines.filter((l) => !path.includes("only_failed") || l.result === "failed"), next_cursor: null } as never;
    if (path.startsWith("/api/stock-counts/c1/uncounted")) return (path.includes("cursor") ? { ...uncounted, items: [{ ...uncounted.items[0], product_id: "p7", name: { en: "Coffee" } }], next_cursor: null } : uncounted) as never;
    if (path.startsWith("/api/stock-counts/c1/set-aside")) return aside as never;
    if (path.includes("/entries?product_id=")) return { items: [entry({ id: `e-${/product_id=(\w+)/.exec(path)![1]}` })], next_cursor: null } as never;
    if (path === "/api/stock-counts/c1/entries") return { items: [entry()], next_cursor: null } as never;
    if (path.startsWith("/api/stock-counts/c1/products")) return { items: [], next_cursor: null } as never;
    if (path.endsWith("/reopen")) return (stored = count({ status: "open", version: 5 })) as never;
    if (path.endsWith("/send-back")) return (stored = count({ status: "open", version: 5 })) as never;
    if (path.endsWith("/take-out")) return undefined as never;
    if (path.endsWith("/set-to-zero")) return { count: (stored = count({ status: "review", version: 5 })), products: 57, set_aside: 1 } as never;
    if (path.endsWith("/post")) return (stored = count({ status: "posting", version: 4, progress: { done: 0, total: 600, failed: 0 } })) as never;
    if (path === "/api/categories") return [{ id: "k1", parent_id: null, name: { en: "Food" } }] as never;
    throw new Error(`unexpected ${init.method ?? "GET"} ${path}`);
  });
});
afterEach(() => {
  countKeys.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const MANAGER = ["stock_counts.count", "stock_counts.post", "costs.view", "catalogue.view"];
const routes = (
  <>
    <Route path="/stock/counts" element={<CountListPage />} />
    <Route path="/stock/counts/new" element={<NewCountPage />} />
    <Route path="/stock/counts/:id" element={<CountPage />} />
  </>
);
const show = (permissions = MANAGER, path = "/stock/counts/c1") => renderAt(path, routes, permissions);
const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const ready = async (name: string) => waitFor(() => expect(screen.getByRole("button", { name })).toBeEnabled());
const posts = (action: string) => mocked.mock.calls.filter(([p, i]) => i?.method === "POST" && p.endsWith(`/${action}`)).map(([, i]) => i!.json);
const row = async (name: string) => screen.findByRole("row", { name: new RegExp(name) });

describe("the review", () => {
  it("shows what is missing or extra in words, its value, and what was mended since", async () => {
    show();
    expect(await row("Milk")).toHaveTextContent(/7 pieces.*10 pieces.*3 pieces missing.*-\$1\.50/);
    expect(await row("Yogurt")).toHaveTextContent(/4 pieces extra.*\$4\.00/);
    expect(await row("Yogurt")).toHaveTextContent("The records were corrected by 90 pieces less after the counting. That is already in this number.");
    expect(await row("Soap")).toHaveTextContent("✓ agrees");
    expect(screen.queryByText(/after it was counted/)).toBeNull();
  });

  it("says how late an entry was sent, only to be known", async () => {
    lines = [reviewLine({ late_seconds: 1500 }), reviewLine({ product_id: "p3", name: { en: "Yogurt" }, late_seconds: 60 })];
    show();
    expect(await row("Milk")).toHaveTextContent("Sent 25 minutes after it was counted");
    expect(await row("Yogurt")).not.toHaveTextContent("Sent");
  });

  it("without costs.view there is no value anywhere", async () => {
    totals = totalsOf({ without_cost: null, surplus_minor: null, missing_minor: null });
    lines = lines.map((l) => ({ ...l, unit_cost_micro: null, value_minor: null }));
    const { container } = show(MANAGER.filter((p) => p !== "costs.view"));
    await row("Milk");
    expect(screen.queryByRole("columnheader", { name: "Value" })).toBeNull();
    await ready("Update the stock");
    await press("Update the stock");
    expect((await screen.findByRole("dialog")).textContent).not.toMatch(/\$|Missing:/);
    expect(container.textContent).not.toMatch(/\$|cost/i);
  });

  it("sends chosen products back to be counted", async () => {
    show();
    await row("Milk");
    await userEvent.click(screen.getByLabelText("Count Milk again"));
    await userEvent.click(screen.getByLabelText("Count Yogurt again"));
    await press("Send 2 products back to be counted again");
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText(/what was counted of these goes: Milk, Yogurt\./)).toBeInTheDocument();
    await userEvent.click(dialog.getByRole("button", { name: "Send back" }));
    expect(await screen.findByText("Where are you counting?")).toBeInTheDocument();
    expect(await screen.findByText("Sent back to be counted again: Milk, Yogurt.")).toBeInTheDocument();
    // one step, for the count as it was reviewed
    expect(mocked.mock.calls.filter(([, i]) => i?.method === "POST").map(([p, i]) => [p.split("/").at(-1), i!.json])).toEqual([["send-back", { version: 4, product_ids: ["p1", "p3"] }]]);
  });

  it.each([true, false])("sending back without an answer: says so, and what became of it (done: %s)", async (done) => {
    show();
    await row("Milk");
    await userEvent.click(screen.getByLabelText("Count Milk again"));
    await press("Send 1 product back to be counted again");
    extra = (path) => {
      if (!path.endsWith("/send-back")) return undefined;
      if (done) stored = count({ status: "open", version: 5 });
      throw new ApiError(0, "network_error", "x");
    };
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Send back" }));
    if (done) expect(await screen.findByText(/The count is open again\. See under .Still to count. whether these are listed: Milk\./)).toBeInTheDocument();
    else {
      expect(await screen.findByText(/No answer from the server/)).toBeInTheDocument();
      expect(screen.queryByText(/count is open again/)).toBeNull();
    }
  });

  it("lists what was not counted, by pages, and what to count by hand and why", async () => {
    show();
    expect(await screen.findByText(/57 products were not counted, though their stock is not zero: 1,200 pieces and 3\.500 kg in all\./)).toBeInTheDocument();
    await press("Show them");
    expect(await row("Tea")).toHaveTextContent("40 pieces");
    await press("Load more");
    expect(await row("Coffee")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Count by hand: 1 product" })).toBeInTheDocument();
    expect(await row("Bread")).toHaveTextContent(/Counted in .SC.000009/);
  });

  it("sets to zero only after saying how many products and pieces, and what is left out", async () => {
    show();
    await ready("Not found: set to zero");
    await press("Not found: set to zero");
    const dialog = await screen.findByRole("dialog", { name: "Set 57 products to zero?" });
    expect(dialog).toHaveTextContent("57 products were not found. Setting them to zero changes the stock by 1,200 pieces and 3.500 kg in all. Left out is 1 product that has to be counted by hand. The stock changes only when you update it.");
    expect(posts("set-to-zero")).toEqual([]);
    await userEvent.click(within(dialog).getByRole("button", { name: "Not found: set to zero" }));
    expect(await screen.findByText("57 products will be zero when you update the stock. 1 product was left out.")).toBeInTheDocument();
    expect(posts("set-to-zero")).toEqual([{ version: 4 }]);
  });

  it("states the totals before posting, then shows how far it is", async () => {
    show();
    await ready("Update the stock");
    await press("Update the stock");
    const dialog = await screen.findByRole("dialog", { name: "Update the stock of 2 products?" });
    expect(dialog).toHaveTextContent("Missing: \u2068-$1.50\u2069. Extra: \u2068$4.00\u2069. 58 products were not counted and stay as they are. This cannot be undone.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Update the stock" }));
    expect(await screen.findByText("0 of 600 products done")).toBeInTheDocument();
    expect(posts("post")).toEqual([{ version: 4 }]);
    expect(screen.getByRole("progressbar", { name: "Updating the stock" })).toHaveAttribute("value", "0");
    expect(screen.getByText("You may leave this page. It goes on by itself.")).toBeInTheDocument();
    stored = count({ status: "posting", version: 4, progress: { done: 450, total: 600, failed: 2 } });
    expect(await screen.findByText("450 of 600 products done", undefined, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByText(/2 products could not be updated/)).toBeInTheDocument();
    totals = totalsOf({ different: 600 });
    lines = [reviewLine({ result: "failed", error: "quantity_invalid" })];
    stored = count({ status: "posted", version: 4, posted_at: "2026-12-25T11:00:00Z", posted_by_name: "Mona", progress: { done: 600, total: 600, failed: 2 } });
    expect(await screen.findByText(/Finished\. The stock of 598 products was updated\./, undefined, { timeout: 4000 })).toBeInTheDocument();
  }, 12_000);

  it.each(["post", "set-to-zero"])("a count that changed meanwhile is read again, and said so (%s)", async (action) => {
    const [name, yes] = action === "post" ? ["Update the stock", "Update the stock"] : ["Not found: set to zero", "Not found: set to zero"];
    show();
    await ready(name);
    extra = (path) => {
      if (!path.endsWith(`/${action}`)) return undefined;
      stored = count({ status: "review", version: 7 });
      totals = totalsOf({ different: 9 });
      throw new ApiError(409, "count_changed", "x");
    };
    await press(name);
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: yes }));
    expect(await screen.findByText("The count changed meanwhile. It was read again: check it once more.")).toHaveFocus();
    extra = () => undefined;
    await ready("Update the stock");
    await press("Update the stock");
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Update the stock of 9 products?");
    await userEvent.click(within(dialog).getByRole("button", { name: "Update the stock" }));
    await waitFor(() => expect(posts("post").at(-1)).toEqual({ version: 7 }));
  });

  it("a lost answer to posting shows what became of it", async () => {
    show();
    await ready("Update the stock");
    extra = (path) => {
      if (!path.endsWith("/post")) return undefined;
      stored = count({ status: "posting", version: 4, progress: { done: 50, total: 600, failed: 0 } });
      throw new ApiError(0, "network_error", "x");
    };
    await press("Update the stock");
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Update the stock" }));
    expect(await screen.findByText("50 of 600 products done")).toBeInTheDocument();
    expect(posts("post")).toHaveLength(1);
  });

  it("someone who only posts can review, and not count", async () => {
    show(["stock_counts.post"]);
    await row("Milk");
    expect(screen.getByLabelText("Count Milk again")).toBeInTheDocument(); // to be counted by others
    expect(screen.queryByRole("button", { name: "Go on counting" })).toBeNull();
    expect(screen.getByRole("button", { name: "Take Milk out of this count" })).toBeInTheDocument();
  });
});

describe("a posted count", () => {
  const posted = (failed = 0) => count({ status: "posted", version: 4, posted_at: "2026-12-25T11:00:00Z", posted_by_name: "Mona", progress: { done: 2, total: 2, failed } });

  it("lists what failed with the reason", async () => {
    stored = posted(2);
    lines = [reviewLine({ result: "failed", error: "quantity_invalid" }), reviewLine({ product_id: "p9", name: { en: "Oil" }, result: "failed", error: "ZeroDivisionError" })];
    show();
    expect(await screen.findByText(/No stock had to be changed\. 2 products could not be updated: see below\./)).toBeInTheDocument();
    const failed = within(await screen.findByRole("region", { name: "Not updated" }));
    expect(await failed.findByRole("row", { name: /Milk/ })).toHaveTextContent(/Not updated: (?!the program)\w+/);
    expect(failed.getByRole("row", { name: /Oil/ })).toHaveTextContent("Not updated: the program could not do it");
  });

  it("prints only what differs, and values only when they are ticked", async () => {
    stored = posted();
    let paper = "";
    vi.stubGlobal("print", vi.fn(() => (paper = document.getElementById("count-print-root")!.textContent!)));
    show();
    await row("Milk");
    await press("Print the count");
    await waitFor(() => expect(paper).toContain("Milk"));
    expect(paper).toContain("3 pieces missing");
    expect(paper).toContain("Only the products with a difference.");
    expect(paper).not.toMatch(/Soap|\$|Value/);
    act(() => void window.dispatchEvent(new Event("afterprint")));
    await userEvent.click(screen.getByLabelText("With values"));
    await userEvent.click(screen.getByLabelText("Also what agreed"));
    await press("Print the count");
    await waitFor(() => expect(paper).toContain("Soap"));
    expect(paper).toMatch(/-\$1\.50/);
  });

  it("offers no values to print without costs.view", async () => {
    stored = posted();
    show(["stock_counts.post"]);
    await row("Milk");
    expect(screen.queryByLabelText("With values")).toBeNull();
  });

  it("a clerk sees only what was counted", async () => {
    stored = { ...posted(), progress: null };
    show(["stock_counts.count"]);
    expect(await row("Milk")).toHaveTextContent("12 pieces");
    expect(mocked.mock.calls.some(([p]) => p.includes("/review"))).toBe(false);
  });

  it("the sheet is in the shop's language and direction, on a named A4 page", () => {
    const html = renderToStaticMarkup(<CountSheet count={posted()} lines={lines} totals={totals} withValue={false} everything store={{ ...STORE, default_locale: "ar" }} now={new Date("2026-12-25T12:00:00Z")} />);
    expect(html).toContain('dir="rtl"');
    expect(html).toContain("حليب");
    const css = readFileSync("src/features/counts/countSheet.css", "utf8");
    expect(css).toMatch(/@page count\s*\{\s*size:\s*A4;/);
    expect(css).toMatch(/body\.printing-count > #count-print-root\s*\{[^}]*page:\s*count/);
  });
});

describe("the list and a new count", () => {
  it("says where each count stands, who and when, and what to do there", async () => {
    extra = (path) => (path.startsWith("/api/stock-counts?") ? {
      items: [count(), count({ id: "c2", number: "SC-000002", status: "review", scope: "category", category_id: "k1", category_name: { en: "Food" } }), count({ id: "c3", number: "SC-000003", status: "posted", scope: "negative", posted_by_name: "Mona", posted_at: "2026-12-25T11:00:00Z" })],
      next_cursor: null,
    } : undefined);
    show(MANAGER, "/stock/counts");
    expect(await row("SC-000001")).toHaveTextContent(/The whole shop.*Being counted.*Omar.*Dec 25, 2026/);
    expect(await row("SC-000002")).toHaveTextContent(/Category: .Food.*In review/);
    expect(await row("SC-000003")).toHaveTextContent(/Products below zero.*Finished.*Mona/);
    expect(screen.getAllByRole("link", { name: /: SC-/ }).map((l) => l.getAttribute("aria-label"))).toEqual(["Count: SC-000001", "Review: SC-000002", "Open: SC-000003"]);
  });

  it("starts the count that was asked for once, though the answer is lost", async () => {
    let tries = 0;
    extra = (_, init) => {
      if (init.method !== "PUT") return undefined;
      if (++tries === 1) throw new ApiError(0, "network_error", "x");
      return (stored = count({ scope: "negative" }));
    };
    mocked.mock.calls.length = 0;
    show(MANAGER, "/stock/counts/new?scope=negative");
    expect(await screen.findByRole("radio", { name: /Products below zero/ })).toBeChecked();
    await press("Start counting");
    expect(await screen.findByText(/it will not be started twice/)).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /The whole shop/ })).toBeDisabled();
    await press("Try again");
    await waitFor(() => expect(tries).toBe(2));
    const sent = mocked.mock.calls.filter(([, i]) => i?.method === "PUT");
    expect(sent.map(([, i]) => i!.json)).toEqual([{ scope: "negative" }, { scope: "negative" }]);
    expect(sent[0][0]).toBe(sent[1][0]);
  });

  it("a category has to be chosen", async () => {
    show(MANAGER, "/stock/counts/new");
    expect(await screen.findByRole("button", { name: "Start counting" })).toBeDisabled();
    await userEvent.click(screen.getByRole("radio", { name: /One category/ }));
    expect(screen.getByRole("button", { name: "Start counting" })).toBeDisabled();
    await userEvent.selectOptions(await screen.findByLabelText("Category"), await screen.findByRole("option", { name: "Food" }));
    extra = (_, init) => (init.method === "PUT" ? count({ scope: "category", category_id: "k1" }) : undefined);
    await press("Start counting");
    await waitFor(() => expect(mocked.mock.calls.find(([, i]) => i?.method === "PUT")![1]!.json).toEqual({ scope: "category", category_id: "k1" }));
  });
});
