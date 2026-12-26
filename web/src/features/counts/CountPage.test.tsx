import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route } from "react-router-dom";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type ApiInit } from "../../api/client";
import { PendingLinesHost } from "../../app/PendingLinesHost";
import { initI18n } from "../../i18n";
import { forgetCodes } from "../../lib/knownCodes";
import { entryQueue, forgetPendingLines, retryAll } from "../../lib/pendingLines";
import { fakeTabs } from "../../test/fakeTabs";
import { withoutIds } from "../../test/withoutIds";
import { renderAt } from "../products/testUtils";
import { CountPage } from "./CountPage";
import { IDLE_MS } from "./Counting";
import { count, entry } from "./testData";
import type { Count, Entry, ToCount } from "./types";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const scanOf = (id: string, name: string, over: object = {}) => ({ product_id: id, sku: name.toUpperCase(), name: { en: name }, unit_type: "each", track_expiry: false, quantity: 1, source: "barcode", ...over });
const CODES: Record<string, ReturnType<typeof scanOf>> = {
  "60010018": scanOf("p1", "Milk"), "16001018": scanOf("p1", "Milk", { quantity: 24, source: "case" }), "60010032": scanOf("p3", "Yogurt"),
  "16001032": scanOf("p3", "Yogurt", { quantity: 6, source: "case" }),
  "20000018": scanOf("p2", "Rice", { unit_type: "weight", quantity: null, source: "plu" }), "21000018": scanOf("p2", "Rice", { unit_type: "weight", quantity: 1250, source: "scale" }),
};
const [MILK, MILK_BOX, YOG, YOG_BOX, RICE, RICE_LABEL] = ["60010018", "16001018", "60010032", "16001032", "20000018", "21000018"];
const PRODUCTS = Object.fromEntries(Object.values(CODES).map((c) => [c.product_id, c]));

let stored: Count;
let entries: Entry[];
let toCount: ToCount[];
let online: boolean;
type Extra = (path: string, init: ApiInit) => unknown;
let extra: Extra;
let uninstall = () => {};

beforeAll(async () => {
  // jsdom gives events the time of Date, which stands still here; a browser's own clock does not.
  window.addEventListener("keydown", (e) => Object.defineProperty(e, "timeStamp", { value: performance.now() }), true);
  await initI18n("en");
});
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-25T10:00:00Z") });
  sessionStorage.clear();
  forgetCodes();
  stored = count();
  entries = [];
  toCount = [];
  online = true;
  extra = () => undefined;
  uninstall = fakeTabs().install();
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    if (!online) throw new ApiError(0, "network_error", "x");
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    const json = init.json as Record<string, unknown>;
    if (path === "/api/stock/scan") {
      const found = CODES[json.code as string];
      if (!found) throw new ApiError(404, "unknown_barcode", "x");
      return found as never;
    }
    if (path === "/api/stock-counts/c1") return stored as never;
    if (path.startsWith("/api/stock-counts/c1/products")) return { items: toCount, next_cursor: null } as never;
    if (path.startsWith("/api/stock-counts/c1/entries?product_id=")) {
      const id = /product_id=(\w+)/.exec(path)![1];
      return { items: entries.filter((e) => e.product_id === id), next_cursor: null } as never;
    }
    if (path === "/api/stock-counts/c1/entries") return { items: entries, next_cursor: null } as never;
    const put = /^\/api\/stock-counts\/c1\/entries\/(.+)$/.exec(path);
    if (put) {
      const { replaces = [], age_seconds: _age, after: _after, ...sent } = json as { replaces?: string[]; after?: string[]; age_seconds: number; product_id: string };
      const { sku, name, unit_type } = PRODUCTS[sent.product_id];
      const made = entry({ sku, name, unit_type: unit_type as "each", ...sent, id: put[1], counted_by_name: "Mona" });
      entries = [made, ...entries.filter((e) => e.id !== made.id && !replaces.includes(e.id))];
      return made as never;
    }
    if (path === "/api/stock-counts/c1/take-out") {
      entries = entries.filter((e) => e.product_id !== json.product_id);
      return undefined as never;
    }
    if (path === "/api/stock-counts/c1/to-review") return (stored = count({ ...stored, status: "review", version: 2 })) as never;
    if (path === "/api/stock-counts/c1/reopen") return (stored = count({ ...stored, status: "open", version: 3 })) as never;
    throw new Error(`unexpected ${init.method ?? "GET"} ${path}`);
  });
});
afterEach(() => {
  forgetPendingLines();
  uninstall();
  vi.useRealTimers();
});

const CLERK = ["stock_counts.count", "catalogue.view"];
const routes = (
  <>
    <Route path="/stock/counts/:id" element={<><PendingLinesHost /><CountPage /></>} />
    <Route path="/stock/counts" element={<><PendingLinesHost /><p>All counts</p></>} />
  </>
);
const show = (permissions = CLERK) => renderAt("/stock/counts/c1", routes, permissions);
/** The phone is put away and taken out again later. */
function sleepUntil(time: string) {
  Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
  document.dispatchEvent(new Event("visibilitychange"));
  Reflect.deleteProperty(document, "visibilityState");
  vi.setSystemTime(new Date(time));
}
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const press = (name: string | RegExp) => userEvent.click(button(name));
const pause = (ms: number) => act(() => new Promise((r) => setTimeout(r, ms)));
const at = async (name: "Shelf" | "Stockroom") => userEvent.click(await screen.findByRole("radio", { name: new RegExp(name) }));
async function scan(code: string) {
  await userEvent.type(await screen.findByLabelText("Scan a barcode"), `${code}{Enter}`);
}
const burst = (code: string) => userEvent.keyboard(`${code}{Enter}`);
const form = (name: string) => screen.findByRole("form", { name });
const puts = () => mocked.mock.calls.filter(([p, i]) => i?.method === "PUT" && p.includes("/entries/")).map(([p, i]) => ({ id: p.split("/").at(-1), ...(i!.json as object) }));
const type = async (text: string) => {
  const field = await screen.findByLabelText(/^How many/);
  await userEvent.clear(field);
  await userEvent.type(field, text);
};
const counted = async (name: string) => within(await screen.findByRole("region", { name: "Counted so far" })).findByRole("row", { name: new RegExp(name) });

describe("counting", () => {
  it("asks where first, then scan, quantity, saved, and the box is ready again", async () => {
    show();
    expect(await screen.findByText("Where are you counting?")).toBeInTheDocument();
    expect(screen.queryByLabelText("Scan a barcode")).toBeNull();
    expect(screen.getByText(/do not move goods between the stockroom and the shelf/)).toBeInTheDocument();
    await at("Stockroom");
    await scan(MILK);
    expect(within(await form("Milk")).getByText("In the stockroom")).toBeInTheDocument();
    expect(screen.getByLabelText("How many pieces are here?")).toHaveValue(""); // one piece only says which it is
    await type("12");
    await press("Save");
    await waitFor(() => expect(puts()).toEqual([{ id: expect.any(String), product_id: "p1", area: "stockroom", quantity: 12, age_seconds: 0 }]));
    expect(await screen.findByText("Milk: 12 pieces counted (Stockroom)")).toBeInTheDocument();
    expect(await counted("Milk")).toHaveTextContent(/12 pieces.*Stockroom.*Saved/);
    expect(screen.getByLabelText("Scan a barcode")).toHaveFocus();
    // where one counts never changes by itself
    expect(screen.getByRole("radio", { name: /Stockroom/ })).toBeChecked();
  });

  it("a case adds its pieces, a label its weight, and another product then saves it", async () => {
    show();
    await at("Shelf");
    await scan(MILK_BOX);
    await form("Milk");
    await burst(MILK_BOX);
    await waitFor(() => expect(screen.getByLabelText("How many pieces are here?")).toHaveValue("48"));
    await pause(600);
    await burst(RICE_LABEL);
    await form("Rice");
    expect(await screen.findByLabelText("How many kg are here?")).toHaveValue("1.25");
    await waitFor(() => expect(puts()).toMatchObject([{ product_id: "p1", quantity: 48 }]));
    // what was typed is not saved behind the clerk's back
    await type("2");
    await pause(600);
    await burst(YOG);
    expect(await screen.findByText("Yogurt is waiting. Finish Rice first.")).toBeInTheDocument();
    await press("Save");
    await waitFor(() => expect(puts()).toMatchObject([{ quantity: 48 }, { product_id: "p2", quantity: 2000 }]));
    await form("Yogurt");
  });

  it("the same product again: add to it, or replace it; the other area is kept apart", async () => {
    entries = [entry({ id: "e1", quantity: 5 }), entry({ id: "e2", quantity: 7, counted_by_name: "Layla" }), entry({ id: "e3", area: "stockroom", quantity: 24 })];
    show();
    await at("Shelf");
    await scan(MILK);
    const milk = within(await form("Milk"));
    expect(await milk.findByText(/Already counted here: 12 pieces/)).toHaveTextContent(/Omar.: 5 pieces · .Layla.: 7 pieces/);
    expect(milk.getByText("In the stockroom: 24 pieces. That is kept.")).toBeInTheDocument();
    expect(milk.getByText("Add to 12 pieces, or replace?")).toBeInTheDocument();
    await type("3");
    await pause(230);
    await userEvent.keyboard("{Enter}"); // does not decide
    expect(puts()).toEqual([]);
    expect(button("Add to 12")).toHaveFocus();
    await userEvent.click(button("Add to 12"));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0]).toEqual({ id: expect.any(String), product_id: "p1", area: "shelf", quantity: 3, age_seconds: 0 });

    await scan(MILK);
    await screen.findByText("Add to 15 pieces, or replace?");
    await type("14");
    await press("Replace 15");
    await waitFor(() => expect(puts()).toHaveLength(2));
    const second = puts()[1] as unknown as { replaces: string[]; quantity: number };
    expect([second.quantity, new Set(second.replaces)]).toEqual([14, new Set(["e1", "e2", puts()[0].id])]);
    await waitFor(async () => expect(within(await screen.findByRole("region", { name: "Counted so far" })).getAllByRole("row", { name: /Milk/ })).toHaveLength(2));
  });

  it("does not save before it knows what is counted already, and says if it cannot know", async () => {
    let answer = (_: unknown) => {};
    extra = (path) => (path.includes("product_id=") ? new Promise((_, fail) => (answer = () => fail(new ApiError(0, "network_error", "x")))) : undefined);
    show();
    await at("Shelf");
    await scan(MILK);
    await form("Milk");
    await type("3");
    expect(screen.getByText("Checking what is already counted…")).toBeInTheDocument();
    expect(button("Save")).toBeDisabled();
    await act(async () => answer(null));
    expect(await screen.findByText(/other people may have counted this too/)).toBeInTheDocument();
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(1));
  });

  it("changes what is on the list where it was counted, not where the clerk is now", async () => {
    entries = [entry({ id: "e3", area: "stockroom", quantity: 24 })];
    show();
    await at("Shelf");
    await userEvent.click(within(await counted("Milk")).getByRole("button", { name: "Change Milk, Stockroom" }));
    expect(within(await form("Milk")).getByText("In the stockroom")).toBeInTheDocument();
    await type("20");
    await press("Replace 24");
    await waitFor(() => expect(puts()).toMatchObject([{ area: "stockroom", quantity: 20, replaces: ["e3"] }]));
    expect(screen.getByRole("radio", { name: /Shelf/ })).toBeChecked();
  });

  it("asks about a number that can hardly be right, comparing it with nothing", async () => {
    entries = [entry({ quantity: 2 })];
    show([...CLERK, "stock_counts.post"]);
    await at("Shelf");
    await scan(YOG);
    await form("Yogurt");
    await type("9999");
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(1));
    await scan(YOG_BOX);
    await screen.findByText("Add to 9,999 pieces, or replace?");
    await type("10001");
    await press("Replace 9,999");
    const dialog = within(await screen.findByRole("dialog", { name: "Is 10,001 pieces right?" }));
    expect(dialog.getByText("Yogurt: that is very much.")).toBeInTheDocument();
    await userEvent.click(dialog.getByRole("button", { name: "Yes, save it" }));
    await waitFor(() => expect(puts()).toHaveLength(2));
    await scan(MILK);
    await form("Milk");
    await type("6001234567890");
    await userEvent.click(await screen.findByRole("button", { name: /^Add to/ }));
    expect(await screen.findByText("This looks like a barcode. Type the quantity here.")).toBeInTheDocument();
    expect(puts()).toHaveLength(2);
  });

  it("tells nobody what the system expects", async () => {
    stored = count({ scope: "negative" });
    toCount = [{ product_id: "p3", sku: "YOG", name: { en: "Yogurt" }, unit_type: "each", counted: false, again: false }];
    entries = [entry({ quantity: 12 })];
    const { container } = show(CLERK);
    await at("Shelf");
    await scan(MILK);
    await screen.findByText(/Already counted here/);
    const text = withoutIds(container.innerHTML).toLowerCase();
    for (const word of ["expected", "difference", "missing", "in stock", "system", "below zero:"]) expect(text).not.toContain(word);
    const asked = mocked.mock.calls.map(([p]) => p);
    expect(asked.filter((p) => /review|uncounted|set-aside|\/api\/stock(\?|$)/.test(p))).toEqual([]);
  });
});

describe("counting by scanning every piece", () => {
  const scanning = () => userEvent.click(screen.getByLabelText(/Count by scanning/));

  it("each scan adds one, a case its pieces, and it is one entry once another product comes", async () => {
    show();
    await at("Shelf");
    await scanning();
    await scan(MILK);
    await burst(MILK);
    await burst(MILK);
    await burst(MILK_BOX);
    const tally = await screen.findByRole("region", { name: "Milk" });
    await waitFor(() => expect(tally).toHaveTextContent("27 pieces"));
    await press("Take back 24 pieces");
    expect(tally).toHaveTextContent("3 pieces");
    expect(puts()).toEqual([]);
    await pause(300);
    await burst(YOG);
    await waitFor(() => expect(puts()).toMatchObject([{ product_id: "p1", area: "shelf", quantity: 3 }]));
    expect(await screen.findByRole("region", { name: "Yogurt" })).toHaveTextContent("1 piece");
    // going to the other area saves it where it was counted
    await at("Stockroom");
    await waitFor(() => expect(puts()).toMatchObject([{ quantity: 3 }, { product_id: "p3", area: "shelf", quantity: 1 }]));
    // goods without a weight on the label are typed
    await scan(RICE);
    await form("Rice");
  });

  it("is saved by itself when nothing is scanned for a while, and survives a reload", async () => {
    const kept = vi.spyOn(Storage.prototype, "setItem");
    const view = show();
    await at("Shelf");
    await scanning();
    await scan(MILK);
    await burst(MILK);
    await waitFor(() => expect(screen.getByRole("region", { name: "Milk" })).toHaveTextContent("2 pieces"));
    // at no moment does the draft hold a scan both in the tally and still waiting
    const drafts = kept.mock.calls.filter(([k]) => k.startsWith("line-draft:")).map(([, v]) => JSON.parse(v) as { tally: { units: number } | null; waiting: unknown[] });
    kept.mockRestore();
    expect(drafts.map((d) => (d.tally?.units ?? 0) + (d.tally && d.waiting.length > 0 ? d.waiting.length : 0)).every((n, i, all) => i === 0 || n >= all[i - 1])).toBe(true);
    const draft = sessionStorage.getItem("line-draft:u1:count.c1")!;
    view.unmount(); // a reload does not clear the draft
    sessionStorage.setItem("line-draft:u1:count.c1", draft);
    vi.useRealTimers();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    show();
    expect(await screen.findByRole("region", { name: "Milk" })).toHaveTextContent("2 pieces");
    expect(screen.getByRole("radio", { name: /Shelf/ })).toBeChecked();
    expect(screen.getByText("You had not saved this. Check it.")).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(IDLE_MS + 100));
    await waitFor(() => expect(puts()).toMatchObject([{ product_id: "p1", quantity: 2 }]));
  });
});

describe("where and when something was counted", () => {
  const ageOfLast = () => (puts().at(-1) as unknown as { age_seconds: number }).age_seconds;

  it("a tally, and a form that scans filled, are as old as their last scan; what is typed is new", async () => {
    show();
    await at("Shelf");
    await scan(MILK_BOX);
    await form("Milk");
    await pause(1200);
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(ageOfLast()).toBeGreaterThan(1);
    await scan(YOG_BOX);
    await form("Yogurt");
    await pause(1200);
    await type("5");
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(2));
    expect(ageOfLast()).toBe(0);
    await userEvent.click(screen.getByLabelText(/Count by scanning/));
    await scan(MILK);
    await screen.findByRole("region", { name: "Milk" });
    await pause(1200);
    await burst(MILK);
    await waitFor(() => expect(screen.getByRole("region", { name: "Milk" })).toHaveTextContent("2 pieces"));
    await pause(700);
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(3));
    expect(ageOfLast()).toBeGreaterThan(0.6);
    expect(ageOfLast()).toBeLessThan(1.7); // not from the first scan on
  }, 15_000);

  it("the draft keeps the time, too", async () => {
    show();
    await at("Shelf");
    await userEvent.click(screen.getByLabelText(/Count by scanning/));
    await scan(MILK);
    await screen.findByRole("region", { name: "Milk" });
    const draft = JSON.parse(sessionStorage.getItem("line-draft:u1:count.c1")!) as { tally: { area: string; when: { at: number } } };
    expect(draft.tally).toMatchObject({ area: "shelf", when: { at: new Date("2026-12-25T10:00:00Z").getTime() } });
  });

  it("a scan that waits belongs to where it was scanned, though the clerk went on", async () => {
    let answer = () => {};
    extra = (path) => (path === "/api/stock/scan" ? new Promise((go) => (answer = () => go(CODES[MILK_BOX]))) : undefined);
    show();
    await at("Shelf");
    await scan(MILK_BOX);
    await at("Stockroom");
    await act(async () => answer());
    expect(within(await form("Milk")).getByText("On the shelf")).toBeInTheDocument();
    await press("Save");
    await waitFor(() => expect(puts()).toMatchObject([{ area: "shelf", quantity: 24 }]));
    expect(screen.getByRole("radio", { name: /Stockroom/ })).toBeChecked();
    // the same where every piece is scanned
    await userEvent.click(screen.getByLabelText(/Count by scanning/));
    await scan(MILK_BOX);
    await at("Shelf");
    await act(async () => answer());
    expect(await screen.findByRole("region", { name: "Milk" })).toHaveTextContent("In the stockroom");
    await press("Save");
    await waitFor(() => expect(puts().at(-1)).toMatchObject({ area: "stockroom", quantity: 24 }));
  });
});

describe("what an entry came after, on a slow connection", () => {
  /** Every entry's request hangs until it is answered here. */
  function slowly() {
    const answers: (() => void)[] = [];
    extra = (_, init) => {
      if (init.method !== "PUT") return undefined;
      const nth = answers.length;
      return new Promise((go) => (answers[nth] = () => {
        const made = entry({ id: puts()[nth].id, quantity: 5 });
        entries = [made, ...entries];
        go(made);
      }));
    };
    return { answer: (n: number) => act(async () => answers[n]()) };
  }
  const afterOfLast = () => (puts().at(-1) as unknown as { after?: string[] }).after;
  const typed = async (text: string) => {
    await scan(MILK);
    await form("Milk");
    await type(text);
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(1));
  };

  it("a tally names what was waiting at its last scan, though that has its answer when it is saved", async () => {
    const { answer } = slowly();
    show();
    await at("Shelf");
    await typed("5");
    await userEvent.click(screen.getByLabelText(/Count by scanning/));
    await scan(MILK);
    await screen.findByRole("region", { name: "Milk" });
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem("line-draft:u1:count.c1")!)).toMatchObject({ tally: { after: [puts()[0].id] } }));
    await answer(0);
    await waitFor(() => expect(entryQueue("u1", "c1").snapshot().lines).toEqual([]));
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(2));
    expect(afterOfLast()).toEqual([puts()[0].id]);
  });

  it("the same for a form that a scan filled; what is typed goes by when it is saved", async () => {
    const { answer } = slowly();
    show();
    await at("Shelf");
    await typed("5");
    await scan(MILK_BOX);
    await screen.findByText("Add to 5 pieces, or replace?");
    await answer(0);
    await waitFor(() => expect(entryQueue("u1", "c1").snapshot().lines).toEqual([]));
    await press("Add to 5");
    await waitFor(() => expect(puts()).toHaveLength(2));
    expect(afterOfLast()).toEqual([puts()[0].id]);
    await answer(1);
    await scan(MILK_BOX);
    await screen.findByText("Add to 10 pieces, or replace?");
    await type("7");
    await press("Add to 10");
    await waitFor(() => expect(puts()).toHaveLength(3));
    expect(afterOfLast()).toBeUndefined();
  });

  it("does not name what was saved after the scan, while that was still looked up", async () => {
    toCount = [{ product_id: "p1", sku: "MILK", name: { en: "Milk" }, unit_type: "each", counted: false, again: false }];
    slowly();
    const entriesOnly = extra;
    let found = () => {};
    extra = (path, init) => (path === "/api/stock/scan" ? new Promise((go) => (found = () => go(CODES[MILK_BOX]))) : entriesOnly(path, init));
    show();
    await at("Shelf");
    await scan(MILK_BOX);
    await userEvent.click(within(await screen.findByRole("region", { name: "Still to count" })).getByRole("button", { name: /Milk/ }));
    await form("Milk");
    await type("5");
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(1));
    await act(async () => found());
    await screen.findByText("Add to 5 pieces, or replace?");
    await press("Add to 5");
    await waitFor(() => expect(entryQueue("u1", "c1").snapshot().lines).toHaveLength(2));
    expect(entryQueue("u1", "c1").snapshot().lines[1].values).toEqual({ product_id: "p1", area: "shelf", quantity: 24 });
  });

  it("one that was refused and is saved again came after no more than before", async () => {
    entries = [entry({ id: "e1", quantity: 5 })];
    show();
    await at("Shelf");
    await scan(MILK);
    await screen.findByText(/Already counted here: 5 pieces/);
    await type("6");
    extra = (path) => {
      if (/entries\/[^?]/.test(path)) throw new ApiError(409, "entries_changed", "x");
    };
    await press("Replace 5");
    await screen.findByRole("button", { name: "Look again" });
    // meanwhile another one of it is on its way
    extra = (_, init) => (init.method === "PUT" ? new Promise(() => {}) : undefined);
    act(() => void entryQueue("u1", "c1").put({ id: "p1", name: { en: "Milk" }, unit_type: "each", track_expiry: null }, { product_id: "p1", area: "shelf", quantity: 2 }));
    await userEvent.click(screen.getByRole("button", { name: "Look again" }));
    await userEvent.click(await screen.findByRole("button", { name: /^Add to/ }));
    await waitFor(() => expect(entryQueue("u1", "c1").snapshot().lines).toHaveLength(2));
    expect(entryQueue("u1", "c1").snapshot().lines[1].values).toEqual({ product_id: "p1", area: "shelf", quantity: 6 });
  });
});

describe("what an older version of the page left behind", () => {
  const leave = (tally: object) =>
    sessionStorage.setItem("line-draft:u1:count.c1", JSON.stringify({ area: "shelf", scanning: true, form: null, tally, waiting: [], open: 0 }));
  const MILK_TALLY = { product: { id: "p1", name: { en: "Milk" }, unit_type: "each", track_expiry: null }, units: 3, last: 1, memory: [] };

  it("scans without the place are dropped, and that is said", async () => {
    leave(MILK_TALLY);
    show();
    const LOST = "Milk: 3 pieces scanned but not saved, and the place is not known. Count Milk again.";
    expect(await screen.findByText(LOST)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Milk" })).toBeNull();
    expect(screen.queryByText("You had not saved this. Check it.")).toBeNull();
    await scan(MILK);
    expect(await screen.findByRole("region", { name: "Milk" })).toHaveTextContent("1 piece");
    expect(puts()).toEqual([]);
    // the next scans do not take it away: someone has to have read it
    await press("Save");
    await waitFor(() => expect(puts()).toHaveLength(1));
    const notice = screen.getByText(LOST).closest<HTMLElement>("[role=alert]")!;
    await userEvent.click(within(notice).getByRole("button", { name: "OK" }));
    expect(screen.queryByText(LOST)).toBeNull();
  });
  it("scans with the place, but not what they came after, are kept", async () => {
    leave({ ...MILK_TALLY, area: "shelf", when: { at: Date.now(), own: 0, page: "before", hidden: 0 } });
    show();
    expect(await screen.findByRole("region", { name: "Milk" })).toHaveTextContent("3 pieces");
    await press("Save");
    await waitFor(() => expect(puts()).toMatchObject([{ quantity: 3 }]));
  });
});

describe("without a connection", () => {
  it("what a code from memory filled in waits for the clerk, however complete it looks", async () => {
    show();
    await at("Shelf");
    for (const code of [YOG_BOX, RICE_LABEL]) {
      await scan(code);
      await screen.findByLabelText(/^How many/);
      await press("Close without saving");
    }
    extra = (path) => {
      if (path === "/api/stock/scan") throw new ApiError(503, "http_503", "x");
    };
    await scan(YOG_BOX);
    expect(await screen.findByText("From memory: no connection")).toBeInTheDocument();
    await waitFor(() => expect(button("Save")).toBeEnabled());
    await pause(600);
    await burst(RICE_LABEL);
    expect(await screen.findByText("Rice is waiting. Finish Yogurt first.")).toBeInTheDocument();
    expect(puts()).toEqual([]);
  });

  it("an entry waits, says so, is sent once, and tells the server how old it is", async () => {
    show();
    await at("Shelf");
    await scan(YOG); // so that this browser knows the code
    await form("Yogurt");
    await press("Close without saving");
    await scan(MILK);
    await form("Milk");
    await type("12");
    online = false;
    await press("Save");
    expect(await counted("Milk")).toHaveTextContent("Not saved yet");
    expect(await screen.findByText("1 line not saved yet")).toBeInTheDocument();
    expect(button("I have finished counting")).toBeDisabled();
    // a code from memory is never saved by itself, and is asked about again
    await scan(YOG);
    expect(await screen.findByText("From memory: no connection")).toBeInTheDocument();
    await type("2");
    await waitFor(() => expect(button("Save")).toBeEnabled());
    await press("Save");
    sleepUntil("2026-12-25T10:14:00Z");
    online = true;
    act(() => retryAll());
    await waitFor(async () => expect(await counted("Milk")).toHaveTextContent("Saved"));
    expect(entries.map((e) => [e.product_id, e.quantity])).toEqual([["p3", 2], ["p1", 12]]);
    expect(new Set(puts().map((p) => p.id)).size).toBe(2);
    // it says itself how old it is, and the clerk is not bothered
    expect(puts().filter((p) => (p as unknown as { product_id: string }).product_id === "p1").at(-1)).toMatchObject({ age_seconds: 840 });
    expect(screen.queryByText(/minutes after/)).toBeNull();
  });

  /** The server refuses the next entry like this. */
  async function refusedWith(code: string, details: object | null = null) {
    extra = (path) => {
      if (/entries\/[^?]/.test(path)) throw new ApiError(code === "entry_too_old" ? 422 : 409, code, "x", details);
    };
    show();
    await at("Shelf");
    await scan(MILK_BOX);
    await form("Milk");
    await press("Save");
    return counted("Milk");
  }

  it("one that waited too long is counted again: the old number is told, and not filled in", async () => {
    const row = await refusedWith("entry_too_old");
    await waitFor(() => expect(row).toHaveTextContent("This was counted more than 12 hours ago. Count it again."));
    extra = () => undefined;
    await userEvent.click(within(row).getByRole("button", { name: "Count again" }));
    expect(within(await form("Milk")).getByText("You had counted 24 pieces. That is not used: count again.")).toBeInTheDocument();
    expect(screen.getByLabelText("How many pieces are here?")).toHaveValue("");
    await type("23");
    await press("Save");
    await waitFor(() => expect(puts().at(-1)).toMatchObject({ quantity: 23, age_seconds: 0 }));
  });

  it.each([
    ["recount", null, /This was to be counted again from .2:20 PM. on\. Your earlier count \(24 pieces\) was not used\./],
    ["replaced", null, /This was counted again at .2:20 PM.\. Your earlier count \(24 pieces\) was not used\./],
    ["taken_out", null, /This was taken out of the count at .2:20 PM./],
    ["other_count", "SC-000009", /This was counted in .SC.000009. at .2:20 PM./],
  ])("one that was counted again since is not used, and that is said (%s)", async (reason, number, text) => {
    const row = await refusedWith("entry_replaced", { reason, number, at: "2026-12-25T14:20:00Z" });
    await waitFor(() => expect(row).toHaveTextContent(text));
    expect(within(row).getByRole("button", { name: "Count again" })).toBeInTheDocument();
    await userEvent.click(within(row).getByRole("button", { name: "I have noted it" }));
    expect(entryQueue("u1", "c1").snapshot().lines).toEqual([]);
  });

  it("one that another count has names that count, and can be left out", async () => {
    extra = (path) => {
      if (/entries\/[^?]/.test(path)) throw new ApiError(409, "in_other_count", "x", { number: "SC-000007" });
    };
    show();
    await at("Shelf");
    await scan(MILK_BOX);
    await form("Milk");
    await press("Save");
    const row = await counted("Milk");
    await waitFor(() => expect(row).toHaveTextContent(/being counted in .SC.000007/));
    await userEvent.click(within(row).getByRole("button", { name: "Leave it out" }));
    expect(entryQueue("u1", "c1").snapshot().lines).toEqual([]);
  });

  it("a colleague counted it too before the replacement came: look again", async () => {
    entries = [entry({ id: "e1", quantity: 5 })];
    show();
    await at("Shelf");
    await scan(MILK);
    await screen.findByText(/Already counted here: 5 pieces/);
    await type("6");
    extra = (path) => {
      if (/entries\/[^?]/.test(path)) throw new ApiError(409, "entries_changed", "x");
    };
    entries = [entry({ id: "e2", quantity: 9, counted_by_name: "Layla" }), ...entries];
    await press("Replace 5");
    await userEvent.click(await screen.findByRole("button", { name: "Look again" }));
    expect(await screen.findByText(/Already counted here: 14 pieces/)).toBeInTheDocument();
    expect(screen.getByLabelText("How many pieces are here?")).toHaveValue("6");
    // the six are still those counted before; typed anew, they would be counted now
    extra = () => undefined;
    sleepUntil("2026-12-25T10:05:00Z");
    await press("Add to 14");
    await waitFor(() => expect(puts().at(-1)).toMatchObject({ quantity: 6 }));
    expect((puts().at(-1) as unknown as { age_seconds: number }).age_seconds).toBe(300);
  });
});

describe("the products of the count", () => {
  it("lists what is still to count, what has to be counted again first", async () => {
    stored = count({ scope: "negative" });
    const p = (id: string, name: string, counted: boolean, again = false): ToCount => ({ product_id: id, sku: name, name: { en: name }, unit_type: "each", counted, again });
    toCount = [p("p8", "Bread", false), p("p3", "Yogurt", true), p("p1", "Milk", false, true)];
    show();
    const list = within(await screen.findByRole("region", { name: "Still to count" }));
    expect(await list.findByText("2 of 3 still to count. Scan them, or tap them here.")).toBeInTheDocument();
    expect(list.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["MilkMilk · Count again", "BreadBread"]);
    await at("Shelf");
    await userEvent.click(list.getByRole("button", { name: /Milk/ }));
    await form("Milk");
    await type("0");
    online = false; // on its way counts as counted
    await press("Save");
    expect(await screen.findByText("1 of 3 still to count. Scan it, or tap it here.")).toBeInTheDocument();
  });

  it("takes a wrongly scanned product out, with what is on its way", async () => {
    entries = [entry({ id: "e1" }), entry({ id: "e9", product_id: "p3", name: { en: "Yogurt" } })];
    let waits: ((e: ApiError) => void) | null = null;
    extra = (_, init) => (init.method === "PUT" ? new Promise((_, fail) => (waits = fail)) : undefined);
    show();
    await at("Stockroom");
    await scan(MILK_BOX);
    await screen.findByText(/On the shelf: 12 pieces/);
    await press("Save");
    await waitFor(() => expect(waits).not.toBeNull());
    await userEvent.click(screen.getAllByRole("button", { name: "Take Milk out of this count" })[0]);
    const dialog = within(await screen.findByRole("dialog", { name: "Take Milk out of this count?" }));
    expect(dialog.getByText(/also what others counted/)).toBeInTheDocument();
    await userEvent.click(dialog.getByRole("button", { name: "Take out of this count" }));
    expect(await screen.findByText("Milk is no longer in this count.")).toBeInTheDocument();
    const [, init] = mocked.mock.calls.find(([p]) => p.endsWith("/take-out"))!;
    expect(init!.json).toEqual({ product_id: "p1", entry_ids: ["e1", puts()[0].id] });
    expect(entryQueue("u1", "c1").snapshot().lines).toEqual([]);
    await waitFor(() => expect(screen.queryByRole("row", { name: /Milk/ })).toBeNull());
    expect(await counted("Yogurt")).toBeInTheDocument();
  });
});

describe("handing over", () => {
  it("not with something unsaved; then it is in review, and can be opened again", async () => {
    stored = count({ scope: "negative" });
    toCount = [{ product_id: "p8", sku: "BREAD", name: { en: "Bread" }, unit_type: "each", counted: false, again: false }];
    show();
    await at("Shelf");
    await scan(MILK);
    await form("Milk");
    await type("3");
    await press("I have finished counting");
    expect(screen.getByRole("alert")).toHaveTextContent("Milk is not saved yet.");
    await press("Save");
    await waitFor(() => expect(button("I have finished counting")).toBeEnabled());
    await press("I have finished counting");
    const dialog = within(await screen.findByRole("dialog"));
    expect(dialog.getByText(/1 product is not counted yet\. Are the others finished too\?/)).toBeInTheDocument();
    await userEvent.click(dialog.getByRole("button", { name: "Yes, finished" }));
    expect(await screen.findByText("The counting is finished. A manager checks the result now.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Change|Take/ })).toBeNull();
    await press("Go on counting");
    expect(await screen.findByText("Where are you counting?")).toBeInTheDocument();
  });

  it("what came too late is named, and gets in when the count is opened again", async () => {
    let review = false;
    extra = (_, init) => {
      if (init.method === "PUT" && review) throw new ApiError(409, "count_not_open", "x");
    };
    show();
    await at("Shelf");
    await scan(MILK_BOX);
    await form("Milk");
    review = true;
    stored = count({ status: "review", version: 2 });
    await press("Save");
    const left = within(await screen.findByRole("region", { name: "Not in this count" }));
    expect(left.getByText(/Open the count again, and it is added/)).toBeInTheDocument();
    expect(left.getByRole("listitem")).toHaveTextContent("Milk · 24 pieces · Shelf");
    review = false;
    await press("Go on counting");
    await waitFor(() => expect(entries.map((e) => e.quantity)).toEqual([24]));
    expect(await counted("Milk")).toHaveTextContent("Saved");
  });
});

describe("reads that nobody asked for", () => {
  it("say that they are a poll; the user's own reads and saves do not", async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    entries = [entry()];
    extra = (path) => (path.startsWith("/api/stock-counts/c1/entries") && !path.includes("product_id")
      ? { items: path.includes("cursor") ? [] : entries, next_cursor: path.includes("cursor") ? null : "more" } : undefined);
    const { queryClient } = show();
    await counted("Milk");
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    const polls = () => mocked.mock.calls.map(([path, init]) => [path.replace(/^.*c1/, "").replace(/\?limit=200$/, ""), new Headers(init?.headers).get("X-Background-Poll")] as const);
    await waitFor(() => expect(polls().map(([path]) => path)).toContain("/entries?cursor=more"));
    expect(polls().filter(([, poll]) => poll !== null)).toEqual([]);
    mocked.mockClear();
    await act(() => vi.advanceTimersByTimeAsync(31_000));
    // Every page of a list, too.
    for (const path of ["", "/entries", "/entries?cursor=more", "/products"]) expect(polls(), path).toContainEqual([path, "1"]);
    expect(polls().filter(([, poll]) => poll === null)).toEqual([]);
    mocked.mockClear();
    await act(() => queryClient.refetchQueries({ queryKey: ["counts"] }));
    expect(polls().length).toBeGreaterThan(2);
    expect(polls().filter(([, poll]) => poll !== null)).toEqual([]);
  });
});
