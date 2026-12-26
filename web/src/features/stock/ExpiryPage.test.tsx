import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, useLocation } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { setSessionExpiredHandler } from "../../api/queryClient";
import { clearSessionKeys } from "../../app/clearKeys";
import { initI18n } from "../../i18n";
import { keepUnsavedWork } from "../../lib/unsavedWork";
import { renderAt } from "../products/testUtils";
import { groupOf, type Expiring, type Undated } from "./expiry";
import { ExpiryPage } from "./ExpiryPage";
import { stockAdjustKeys } from "./stockAdjustKey";
import { expiring, undatedGoods } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const OLD = expiring({ batch_id: "b0", product_id: "p0", sku: "CREAM", name: { en: "Cream" }, expiry_date: "2026-12-23", days_left: -2, quantity_remaining: 3 });
const TODAY = expiring({ batch_id: "bt", product_id: "p3", sku: "MILK1", name: { en: "Milk" }, expiry_date: "2026-12-25", days_left: 0 });
const TOMORROW = expiring();
const CHEESE = expiring({ batch_id: "b2", product_id: "p2", sku: "CHS", name: { en: "Cheese" }, unit_type: "weight", lot_code: null, expiry_date: "2026-12-30", days_left: 5, quantity_remaining: 1500, value_minor: null });
const FAR = expiring({ batch_id: "b9", product_id: "p9", sku: "JAM", name: { en: "Jam" }, expiry_date: "2027-01-05", days_left: 11 });

let items: Expiring[];
let undated: Undated[];
let alertDays: number;
let post: (body: Record<string, unknown>) => unknown;
const made = (over: object = {}) => ({ id: "m1", movement_type: "expired", quantity_delta: -8, replayed_at: null, ...over });
beforeAll(() => initI18n("en"));
beforeEach(() => {
  items = [OLD, TODAY, TOMORROW, CHEESE];
  undated = [];
  alertDays = 3;
  post = (body) => {
    items = items.map((i) => (i.batch_id === body.batch_id ? { ...i, quantity_remaining: i.quantity_remaining + (body.quantity_delta as number) } : i)).filter((i) => i.quantity_remaining > 0);
    return made();
  };
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    if (path === "/api/stock/expiring/count") return { count: 4, days: alertDays };
    if (path.startsWith("/api/stock/expiring?")) {
      const days = Number(new URLSearchParams(path.split("?")[1]).get("days"));
      return { items: [...items, FAR].filter((i) => i.days_left <= days), days, next_cursor: null };
    }
    if (path.startsWith("/api/stock/expiring/undated?")) return { items: undated, next_cursor: null };
    if (path === "/api/categories") return [{ id: "c1", parent_id: null, name: { en: "Dairy" } }];
    if (path === "/api/stock/adjustments") return post(init.json as Record<string, unknown>);
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  stockAdjustKeys.clear();
  window.dispatchEvent(new Event("afterprint"));
  vi.unstubAllGlobals();
});

const Stickers = () => {
  const { batch } = useLocation().state as { batch: Expiring };
  return <p>Stickers for {batch.batch_id}, value {String(batch.value_minor)}</p>;
};
const routes = (
  <>
    <Route path="/stock/expiry" element={<ExpiryPage />} />
    <Route path="/labels/markdowns" element={<Stickers />} />
  </>
);
const CLERK = ["stock.view", "stock.record_waste", "markdowns.create", "catalogue.view"];
const show = (permissions = CLERK) => renderAt("/stock/expiry", routes, permissions);
const group = (name: string) => screen.findByRole("region", { name });
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const sent = () => mocked.mock.calls.filter(([p]) => p === "/api/stock/adjustments").map(([, i]) => i!.json as Record<string, unknown>);
const lists = () => mocked.mock.calls.map(([p]) => p).filter((p) => p.startsWith("/api/stock/expiring?"));
const noAnswer = () => { throw new ApiError(0, "network_error", "x"); };
async function throwAway(name = /Throw away: Yogurt/) {
  await userEvent.click(await screen.findByRole("button", { name }));
  return screen.findByRole("dialog");
}
const confirm = (dialog: HTMLElement, name = "Throw away") => userEvent.click(within(dialog).getByRole("button", { name }));

describe("the expiry list", () => {
  it("groups by the days the server counts, whatever the phone's clock says", async () => {
    vi.setSystemTime(new Date("2031-06-01T12:00:00Z"));
    try {
      show();
      expect(await group("Past its date")).toHaveTextContent(/Cream.*2 days ago.*Wednesday, December 23.*23\/12\/2026.*3 pieces left/);
      expect(await group("Today")).toHaveTextContent(/Milk/);
      expect(await group("Tomorrow")).toHaveTextContent(/Yogurt.*Saturday, December 26.*26\/12\/2026.*8 pieces left.*Lot code L1/);
      expect(await group("This week")).toHaveTextContent(/Cheese.*In 5 days.*1\.500 kg left/);
      expect(screen.queryByText("Jam")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
    expect([-1, 0, 1, 2, 7, 8].map(groupOf)).toEqual(["past", "today", "tomorrow", "week", "week", "later"]);
  });

  it("shows later days on request, and from the start if the shop wants to know early", async () => {
    const view = show();
    await group("Today");
    expect(lists()).toEqual(["/api/stock/expiring?days=7"]);
    await userEvent.click(button("Show more days"));
    expect(await group("Later")).toHaveTextContent("Jam");
    expect(lists().at(-1)).toBe("/api/stock/expiring?days=14");
    view.unmount();
    alertDays = 20;
    show();
    await group("Later");
    expect(lists().at(-1)).toBe("/api/stock/expiring?days=20");
  });

  it("filters by category and loads page after page", async () => {
    const usual = mocked.getMockImplementation()!;
    mocked.mockImplementation((path, init) =>
      path.startsWith("/api/stock/expiring?")
        ? Promise.resolve(path.includes("cursor=c2") ? { items: [CHEESE], days: 7, next_cursor: null } : { items: [TODAY], days: 7, next_cursor: "c2" })
        : usual(path, init));
    show();
    await group("Today");
    expect(screen.queryByRole("button", { name: "Show more days" })).toBeNull(); // first all of these days
    await userEvent.click(button("Load more"));
    await group("This week");
    await userEvent.selectOptions(screen.getByLabelText("Category"), await screen.findByRole("option", { name: "Dairy" }));
    await waitFor(() => expect(lists().at(-1)).toContain("category_id=c1"));
  });

  it("offers only to throw away what is past its date, and only what the user may do", async () => {
    const view = show();
    const past = within(await group("Past its date"));
    expect(past.getByRole("button", { name: /Throw away/ })).toBeInTheDocument();
    expect(past.queryByRole("link", { name: /Reduce/ })).toBeNull();
    expect(within(await group("Today")).getByRole("link", { name: /Reduce/ })).toBeInTheDocument();
    view.unmount();
    show(["stock.view"]);
    await group("Today");
    expect(screen.queryByRole("link", { name: /Reduce/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Throw away/ })).toBeNull();
  });

  it("shows values only with costs.view", async () => {
    const view = show();
    await group("Today");
    expect(document.body).not.toHaveTextContent(/value|\$/i);
    view.unmount();
    show([...CLERK, "costs.view"]);
    expect(await group("Tomorrow")).toHaveTextContent("Value: $4.00");
    expect(await group("This week")).toHaveTextContent("Value not known");
  });

  it("opens the sticker page for the batch", async () => {
    show([...CLERK, "costs.view"]);
    await userEvent.click(await screen.findByRole("link", { name: /Reduce: Yogurt/ }));
    // the browser keeps the history entry: no value goes into it
    expect(screen.getByText("Stickers for b1, value null")).toBeInTheDocument();
  });

  it("prints all of the list, with boxes to tick and without values", async () => {
    let printed: HTMLElement | null = null;
    vi.stubGlobal("print", () => {
      expect(document.body).toHaveClass("printing-expiry");
      printed = document.getElementById("expiry-print-root")!.cloneNode(true) as HTMLElement;
    });
    const usual = mocked.getMockImplementation()!;
    mocked.mockImplementation((path, init) =>
      path.startsWith("/api/stock/expiring?")
        ? Promise.resolve(path.includes("cursor=c2") ? { items: [TOMORROW], days: 7, next_cursor: null } : { items: [OLD], days: 7, next_cursor: "c2" })
        : usual(path, init));
    show([...CLERK, "costs.view"]);
    await group("Past its date");
    await userEvent.click(button("Print the list"));
    await waitFor(() => expect(printed).not.toBeNull());
    expect(printed!).toHaveTextContent(/Main Store.*Past its date.*Cream.*Tomorrow.*Yogurt.*26\/12\/2026.*8 pieces/);
    expect(printed!).not.toHaveTextContent(/value|\$/i);
    // to be reduced or thrown away; the first only for what may still be sold
    expect(printed!.querySelectorAll(".expiry-sheet__box")).toHaveLength(3);
  });
});

describe("goods without a known date", () => {
  const throwKefir = () => throwAway(/Throw away: Kefir, No date known/);

  it("are a group of their own, which says why, and with no button to reduce", async () => {
    undated = [undatedGoods(), undatedGoods({ product_id: "p8", name: { en: "Ham" }, unit_type: "weight", quantity: null, being_counted: true, value_minor: null })];
    const view = show([...CLERK, "costs.view"]);
    const part = await group("No date known");
    expect(part).toHaveTextContent("No date is known for these: customers brought them back, or they are older stock.");
    const [kefir, ham] = within(part).getAllByRole("listitem");
    expect(kefir).toHaveTextContent(/Kefir.*Check the shelf.*4 pieces without a known date.*Value: \$2\.00/);
    expect(ham).toHaveTextContent(/Ham.*Check the shelf.*Being counted/);
    expect(ham).not.toHaveTextContent(/value/i);
    expect(within(part).queryByRole("link")).toBeNull();
    view.unmount();
    undated = [];
    show();
    await group("Today");
    expect(screen.queryByText("No date known")).toBeNull();
  });

  it("are thrown away from the stock without a date, as many as were found on the shelf", async () => {
    undated = [undatedGoods()];
    show();
    const dialog = await throwKefir();
    const field = within(dialog).getByLabelText("How many pieces");
    expect(field).toHaveValue(""); // someone has to look first
    await confirm(dialog);
    expect(within(dialog).getByText("Enter more than 0 and at most 4 pieces")).toBeInTheDocument();
    await userEvent.type(field, "3");
    undated = [undatedGoods({ quantity: 1 })];
    await confirm(dialog);
    await screen.findByText("Thrown away: 3 pieces of Kefir.");
    expect(sent()).toEqual([{ product_id: "p7", undated: true, movement_type: "expired", quantity_delta: -3, reason: "Past its date", idempotency_key: expect.any(String) }]);
    await waitFor(async () => expect(await group("No date known")).toHaveTextContent("1 piece without a known date"));
  });

  it("while they are counted, does not tell how many there are, and a lost answer is asked again", async () => {
    undated = [undatedGoods({ quantity: null, being_counted: true, value_minor: null })];
    post = () => { throw new ApiError(409, "batch_short", "x", { batch_id: null, remaining: null }); };
    show();
    const dialog = await throwKefir();
    await userEvent.type(within(dialog).getByLabelText("How many pieces"), "50");
    expect(dialog.textContent).not.toMatch(/\d+ (pieces )?have no/);
    await confirm(dialog);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("there are not that many without a known date");
    post = noAnswer;
    await confirm(dialog);
    await within(dialog).findByText(/it is not recorded twice/);
    await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(within(await group("No date known")).getByRole("button", { name: "Send again: Kefir" })).toBeInTheDocument();
  });

  it("are on the printed list too, with why, and boxes to tick", async () => {
    undated = [undatedGoods()];
    items = [];
    let paper = "";
    let boxes = 0;
    vi.stubGlobal("print", () => {
      const root = document.getElementById("expiry-print-root")!;
      [paper, boxes] = [root.textContent!, root.querySelectorAll(".expiry-sheet__box").length];
    });
    show([...CLERK, "costs.view"]);
    await group("No date known");
    await userEvent.click(button("Print the list"));
    await waitFor(() => expect(paper).toMatch(/No date known.*older stock.*Kefir.*Check the shelf.*4 pieces/));
    expect(paper).not.toMatch(/\$/);
    expect(boxes).toBe(2);
  });
});

describe("throwing away", () => {
  it("sends the batch, all that is left and one key, however often the button is pressed", async () => {
    let answer = (_: unknown) => {};
    post = () => new Promise((r) => (answer = r));
    show();
    const dialog = await throwAway();
    expect(within(dialog).getByLabelText("How many pieces")).toHaveValue("8");
    expect(within(dialog).getByLabelText("Expired")).toBeChecked();
    await userEvent.dblClick(within(dialog).getByRole("button", { name: "Throw away" }));
    items = items.filter((i) => i.batch_id !== "b1");
    await act(async () => answer(made()));
    expect(await screen.findByText("Thrown away: 8 pieces of Yogurt.")).toHaveFocus();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByRole("region", { name: "Tomorrow" })).toBeNull();
    expect(sent()).toEqual([{
      product_id: "p1", batch_id: "b1", movement_type: "expired", quantity_delta: -8, reason: "Short date",
      idempotency_key: expect.stringMatching(/^[0-9a-f-]{36}$/),
    }]);
  });

  it("takes less, but not more than is left", async () => {
    show();
    const dialog = await throwAway(/Throw away: Cheese/);
    const field = within(dialog).getByLabelText("How much, in kg");
    expect(field).toHaveValue("1.5");
    await userEvent.clear(field);
    await userEvent.type(field, "1.6");
    await confirm(dialog);
    expect(within(dialog).getByText("Enter more than 0 and at most 1.500 kg")).toBeInTheDocument();
    expect(sent()).toEqual([]);
    await userEvent.clear(field);
    await userEvent.type(field, "0.5");
    await userEvent.click(within(dialog).getByLabelText("Damaged"));
    await confirm(dialog);
    expect(within(dialog).getByText("Choose one")).toBeInTheDocument();
    await userEvent.click(within(dialog).getByLabelText("Leaking"));
    await confirm(dialog);
    await screen.findByText("Thrown away: 0.500 kg of Cheese.");
    expect(sent()[0]).toMatchObject({ quantity_delta: -500, movement_type: "damaged", reason: "Leaking" });
    expect(await group("This week")).toHaveTextContent("1.000 kg left");
  });

  it("says what is left now when some was sold meanwhile", async () => {
    let left = 5;
    post = () => { throw new ApiError(409, "batch_short", "x", { batch_id: "b1", remaining: left }); };
    show();
    const dialog = await throwAway();
    await confirm(dialog);
    expect(await within(dialog).findByText(/only 5 pieces left now/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText("How many pieces")).toHaveValue("5");
    left = 0;
    await confirm(dialog);
    expect(await within(dialog).findByText(/none of these are left/)).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: "Throw away" })).toBeNull();
    expect(sent()[0].idempotency_key).not.toBe(sent()[1].idempotency_key);
  });

  it("without an answer sends exactly the same again, also after closing, and says it was recorded before", async () => {
    post = noAnswer;
    show();
    let dialog = await throwAway();
    await userEvent.clear(within(dialog).getByLabelText("How many pieces"));
    await userEvent.type(within(dialog).getByLabelText("How many pieces"), "3");
    await confirm(dialog);
    await within(dialog).findByText(/it is not recorded twice/);
    expect(within(dialog).getByLabelText("How many pieces")).toBeDisabled();
    await userEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.getByText(/Yogurt, 3 pieces: no answer from the server/)).toBeInTheDocument();
    expect(within(await group("Tomorrow")).getAllByRole("button").map((b) => b.textContent)).toEqual(["Send again"]); // not a second time
    post = () => made({ replayed_at: "2026-12-25T08:00:00Z" });
    await userEvent.click(button("Send again: Yogurt"));
    dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByLabelText("How many pieces")).toHaveValue("3");
    await confirm(dialog, "Send again");
    expect(await screen.findByText(/Thrown away: 3 pieces of Yogurt\. Already recorded at Dec 25, 2026/)).toBeInTheDocument();
    expect(screen.queryByText(/no answer from the server/)).toBeNull();
    expect(sent()).toHaveLength(2);
    expect(sent()[1]).toEqual(sent()[0]);
  });

  it("goes on after the session ended in between", async () => {
    const off = setSessionExpiredHandler(() => {});
    post = noAnswer;
    const view = show();
    await confirm(await throwAway());
    await screen.findByText(/it is not recorded twice/);
    keepUnsavedWork(); // as AuthProvider does before the page goes
    view.unmount();
    clearSessionKeys();
    post = () => made();
    show();
    await userEvent.click(await screen.findByRole("button", { name: "Send again: Yogurt" }));
    await confirm(await screen.findByRole("dialog"), "Send again");
    await screen.findByText("Thrown away: 8 pieces of Yogurt.");
    expect(sent()[1]).toEqual(sent()[0]);
    off();
  });
});
