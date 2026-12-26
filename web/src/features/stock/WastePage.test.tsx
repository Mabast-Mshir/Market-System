import { onlineManager } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Link, Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { clearSessionKeys } from "../../app/clearKeys";
import { initI18n } from "../../i18n";
import { forgetCodes } from "../../lib/knownCodes";
import { keepUnsavedWork } from "../../lib/unsavedWork";
import { renderAt, STORE } from "../products/testUtils";
import { stockAdjustKeys } from "./stockAdjustKey";
import { WastePage } from "./WastePage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const scanOf = (id: string, name: string, over: object = {}) => ({ product_id: id, sku: name.toUpperCase(), name: { en: name }, unit_type: "each", track_expiry: false, quantity: 1, source: "barcode", ...over });
const YOG = scanOf("p1", "Yogurt", { track_expiry: true });
const SOAP = scanOf("p2", "Soap");
let codes: Record<string, object>;
let batches: Record<string, { id: string; lot_code: string | null; expiry_date: string; quantity_remaining: number | null }[]>;
let inStock: number | null;
let online: boolean;
let post: (body: Record<string, unknown>) => unknown;

beforeAll(() => initI18n("en"));
beforeEach(() => {
  codes = { "1001": YOG, "2002": SOAP, "24024": scanOf("p1", "Yogurt", { quantity: 24, source: "case" }), "3003": scanOf("p3", "Rice", { unit_type: "weight", quantity: null, source: "plu" }) };
  batches = { p1: [{ id: "b1", lot_code: "L1", expiry_date: "2026-12-26", quantity_remaining: 8 }, { id: "b2", lot_code: null, expiry_date: "2027-01-05", quantity_remaining: 40 }] };
  inStock = 48;
  online = true;
  post = () => ({ id: "m1", replayed_at: null });
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    if (!online) throw new ApiError(0, "network_error", "x");
    const body = init.json as Record<string, unknown>;
    if (path === "/api/stock/scan") {
      const found = codes[body.code as string];
      if (!found) throw new ApiError(404, "unknown_barcode", "x");
      return found;
    }
    if (path.startsWith("/api/supplier-returns/batches/")) return batches[path.split("/").at(-1)!] ?? [];
    if (path.startsWith("/api/stock?product_id=")) return { items: [{ quantity: inStock }], next_cursor: null };
    if (path === "/api/stock/adjustments") return post(body);
    throw new Error(`unexpected ${path}`);
  });
});
afterEach(() => {
  stockAdjustKeys.clear();
  forgetCodes();
});

const CLERK = ["stock.view", "stock.record_waste"];
const routes = (
  <>
    <Route path="/stock/waste" element={<><WastePage /><Link to="/else">Elsewhere</Link></>} />
    <Route path="/else" element={<p>Another page</p>} />
  </>
);
const show = (permissions = CLERK) => renderAt("/stock/waste", routes, permissions);
const scan = async (code: string) => userEvent.type(await screen.findByLabelText("Scan a barcode"), `${code}{Enter}`);
const form = (name: string) => screen.findByRole("form", { name });
const press = (name: string | RegExp) => userEvent.click(screen.getByRole("button", { name }));
const record = async () => {
  await waitFor(() => expect(screen.getByRole("button", { name: "Record" })).toBeEnabled());
  await press("Record");
};
const sent = () => mocked.mock.calls.filter(([p]) => p === "/api/stock/adjustments").map(([, i]) => i!.json as Record<string, unknown>);
async function damagedSoap(cause = "Broken") {
  await scan("2002");
  await form("Soap");
  await userEvent.click(screen.getByLabelText("Damaged"));
  await userEvent.click(screen.getByLabelText(cause));
}

describe("recording waste", () => {
  it("scan, count, kind, date, reason, and it is ready for the next", async () => {
    show();
    await scan("1001");
    await form("Yogurt");
    await scan("1001"); // the same again is one more
    await waitFor(() => expect(screen.getByLabelText("How many pieces")).toHaveValue("2"));
    await userEvent.click(screen.getByLabelText("Expired"));
    expect(screen.queryByText("Reason")).toBeNull(); // it says enough
    const dates = within(await screen.findByRole("group", { name: "Which date is on it?" })).getAllByRole("radio");
    expect(dates.map((d) => d.closest("label")!.textContent)).toEqual([
      "26/12/2026 · Saturday, December 26 · Lot code L1 · 8 pieces left",
      "05/01/2027 · Tuesday, January 5 · 40 pieces left",
      "Not sure",
    ]);
    await record();
    expect(await screen.findByText("Choose the date, or Not sure")).toBeInTheDocument();
    expect(sent()).toEqual([]);
    await userEvent.click(dates[1]);
    await record();
    expect(await screen.findByText("Recorded as expired: 2 pieces of Yogurt.")).toBeInTheDocument();
    expect(sent()).toEqual([{
      product_id: "p1", movement_type: "expired", quantity_delta: -2, reason: "Short date", batch_id: "b2",
      idempotency_key: expect.stringMatching(/^[0-9a-f-]{36}$/),
    }]);
    expect(screen.queryByRole("form", { name: "Yogurt" })).toBeNull();
    expect(screen.getByLabelText("Scan a barcode")).toHaveFocus();
    expect(screen.getByRole("region", { name: "Recorded in this visit" })).toHaveTextContent("Yogurt · 2 pieces · Expired · 05/01/2027");
  });

  it("says that goods are past their date only if they are, on the shop's day", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-27T01:30:00Z") });
    try {
      show();
      for (const [date, reason] of [["Lot code L1", "Short date"], ["40 pieces", "Short date"], ["Not sure", "Past its date"]] as const) {
        await scan("1001");
        await form("Yogurt");
        await userEvent.click(screen.getByLabelText("Expired"));
        await userEvent.click(await screen.findByLabelText(new RegExp(date)));
        await userEvent.clear(screen.getByLabelText("How many pieces"));
        await userEvent.type(screen.getByLabelText("How many pieces"), "1");
        await record();
        await screen.findByText(/Recorded as expired/);
        expect(sent().at(-1)!.reason).toBe(reason);
      }
      // the business day of the 26th is over at its cut-off
      vi.setSystemTime(new Date("2026-12-27T09:00:00Z"));
      await scan("1001");
      await form("Yogurt");
      await userEvent.click(await screen.findByLabelText(/Lot code L1/));
      await userEvent.type(screen.getByLabelText("How many pieces"), "1");
      await record();
      await waitFor(() => expect(sent()).toHaveLength(4));
      expect(sent().at(-1)!.reason).toBe("Past its date");
    } finally {
      vi.useRealTimers();
    }
  });

  it("asks for no date if there is none, and names no batch if the clerk is not sure", async () => {
    show();
    await damagedSoap();
    expect(screen.queryByText("Which date is on it?")).toBeNull();
    await record();
    await screen.findByText("Recorded as damaged: 1 piece of Soap.");
    await scan("1001");
    await form("Yogurt");
    // mostly several of a kind: the last kind and reason are there already
    expect(screen.getByLabelText("Damaged")).toBeChecked();
    expect(screen.getByLabelText("Broken")).toBeChecked();
    await userEvent.click(await screen.findByLabelText("Not sure"));
    await record();
    await screen.findByText("Recorded as damaged: 1 piece of Yogurt.");
    expect(sent().map((b) => "batch_id" in b)).toEqual([false, false]);
  });

  it("needs a quantity, the kind and a reason", async () => {
    inStock = 5000;
    show();
    await scan("3003");
    await form("Rice");
    await record();
    expect(screen.getByText("More than 0 kg, with at most 3 decimals")).toBeInTheDocument();
    expect(screen.getByText("Choose one")).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Damaged"));
    await record();
    expect(screen.getByText("Choose one")).toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("Other"));
    await record();
    expect(screen.getByText("Say what happened")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("How much, in kg"), "0.25");
    await userEvent.click(screen.getByLabelText("Expired"));
    await record();
    await waitFor(() => expect(sent()[0]).toMatchObject({ product_id: "p3", quantity_delta: -250 }));
  });

  it("asks before recording more than the stock shows", async () => {
    inStock = 1;
    show();
    await damagedSoap();
    const field = screen.getByLabelText("How many pieces");
    await userEvent.clear(field);
    await userEvent.type(field, "3");
    await record();
    const question = await screen.findByRole("dialog", { name: "Is 3 pieces right?" });
    expect(question).toHaveTextContent("Soap: the stock shows 1 piece.");
    expect(sent()).toEqual([]);
    await userEvent.click(within(question).getByRole("button", { name: "Yes" }));
    await waitFor(() => expect(sent()).toHaveLength(1));
  });

  it.each([["while it is counted", CLERK, null], ["without stock.view", ["stock.record_waste"], 1]])("asks only about very much %s", async (_, permissions, quantity) => {
    inStock = quantity;
    show(permissions);
    await damagedSoap();
    const field = screen.getByLabelText("How many pieces");
    await userEvent.clear(field);
    await userEvent.type(field, "10001");
    await record();
    expect(await screen.findByRole("dialog", { name: "Is 10,001 pieces right?" })).toHaveTextContent("very much at once");
    await press("Back");
    await userEvent.clear(field);
    await userEvent.type(field, "300");
    await record();
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(mocked.mock.calls.some(([p]) => p.startsWith("/api/stock?"))).toBe(permissions.includes("stock.view"));
  });

  it("another product waits by name until this one is recorded", async () => {
    show();
    await damagedSoap();
    await scan("1001");
    expect(await screen.findByText("Yogurt is waiting. Finish Soap first.")).toBeInTheDocument();
    await record();
    await form("Yogurt");
  });

  it("without an answer sends exactly the same again, and nothing else meanwhile", async () => {
    post = () => { throw new ApiError(503, "http_503", "x"); };
    show();
    await damagedSoap();
    await record();
    await screen.findByText(/it is not recorded twice/);
    expect(screen.getByLabelText("How many pieces")).toBeDisabled();
    await scan("1001");
    expect(await screen.findByText("Yogurt is waiting. First send the last one again.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: "Elsewhere" }));
    expect(screen.getByRole("dialog")).toHaveTextContent(/Soap, 1 piece: no answer from the server.*Scanned and waiting: Yogurt/);
    await press("Stay on this page");
    post = () => ({ id: "m1", replayed_at: "2026-12-25T08:00:00Z" });
    await press("Send again");
    expect(await screen.findByText(/Recorded as damaged: 1 piece of Soap\. Already recorded at/)).toBeInTheDocument();
    expect(sent()[1]).toEqual(sent()[0]);
    expect(screen.getByRole("region", { name: "Recorded in this visit" })).toHaveTextContent("It had been recorded before");
    await form("Yogurt");
  });

  it("goes on after the session ended before an answer came", async () => {
    post = () => { throw new ApiError(0, "network_error", "x"); };
    const view = show();
    await damagedSoap();
    await record();
    await screen.findByText(/it is not recorded twice/);
    keepUnsavedWork();
    view.unmount();
    clearSessionKeys();
    post = () => ({ id: "m1", replayed_at: null });
    show();
    expect(await screen.findByText(/signed out before this was recorded/)).toBeInTheDocument();
    await press("Send again");
    await screen.findByText("Recorded as damaged: 1 piece of Soap.");
    expect(sent()[1]).toEqual(sent()[0]);
  });

  it.each([
    [1, "only 1 piece left with this date"],
    [0, "none are left with this date"],
  ])("says that the date has too little left (%i), and asks for it again", async (remaining, text) => {
    post = () => { throw new ApiError(409, "batch_short", "x", { batch_id: "b1", remaining }); };
    batches.p1 = [batches.p1[0]];
    show();
    await scan("1001");
    await form("Yogurt");
    await userEvent.click(screen.getByLabelText("Expired"));
    await userEvent.click(await screen.findByLabelText(/26\/12\/2026/));
    batches.p1 = []; // sold out meanwhile: the list that is read again is empty
    await record();
    const refusal = await screen.findByRole("alert");
    expect(refusal).toHaveTextContent(text);
    expect(refusal).toHaveFocus();
    await waitFor(() => expect(screen.queryByLabelText(/26\/12\/2026/)).toBeNull());
    expect(refusal).toBeInTheDocument();
    await record();
    expect(await screen.findByText("Choose the date, or Not sure")).toBeInTheDocument();
    expect(sent()).toHaveLength(1);
    post = () => ({ id: "m1", replayed_at: null });
    await userEvent.click(screen.getByLabelText("Not sure"));
    expect(screen.queryByText(text)).toBeNull();
    await record();
    await screen.findByText("Recorded as expired: 1 piece of Yogurt.");
    expect(sent()[1]).not.toHaveProperty("batch_id");
  });

  it("a chosen date that is gone before Record is asked for again", async () => {
    batches.p1 = [batches.p1[0]];
    const view = show();
    await scan("1001");
    await form("Yogurt");
    await userEvent.click(screen.getByLabelText("Expired"));
    await userEvent.click(await screen.findByLabelText(/26\/12\/2026/));
    batches.p1 = [];
    await act(() => view.queryClient.refetchQueries({ queryKey: ["stock", "batches"] }));
    await record();
    expect(await screen.findByText("Choose the date, or Not sure")).toBeInTheDocument();
    expect(sent()).toEqual([]);
  });

  describe("when the dates cannot be read", () => {
    let down: boolean;
    beforeEach(() => {
      down = true;
      const usual = mocked.getMockImplementation()!;
      mocked.mockImplementation((path, init) => (down && path.includes("/batches/") ? Promise.reject(new ApiError(0, "network_error", "x")) : usual(path, init)));
    });
    const start = async (code = "1001", name = "Yogurt") => {
      show();
      await scan(code);
      await form(name);
      await screen.findByText(/dates could not be read/);
      await userEvent.click(screen.getByLabelText("Expired"));
    };

    it("nothing is recorded without a date unless the clerk says so", async () => {
      await start();
      await record();
      expect(await screen.findByText("Choose the date, or Not sure")).toBeInTheDocument();
      expect(sent()).toEqual([]);
      await userEvent.click(screen.getByLabelText("Not sure"));
      await record();
      await waitFor(() => expect(sent()).toHaveLength(1));
      expect(sent()[0]).not.toHaveProperty("batch_id");
    });

    it("they are read again on Record, and asked for", async () => {
      await start();
      down = false;
      await record();
      expect(await screen.findByLabelText(/26\/12\/2026/)).toBeInTheDocument();
      expect(screen.getByText("Choose the date, or Not sure")).toBeInTheDocument();
      expect(sent()).toEqual([]);
    });

    it("a product without dates is then recorded at once", async () => {
      await start("2002", "Soap");
      down = false;
      await record();
      await screen.findByText("Recorded as expired: 1 piece of Soap.");
    });

    it("they are read again when the connection is back", async () => {
      await start();
      down = false;
      act(() => {
        onlineManager.setOnline(false);
        onlineManager.setOnline(true);
      });
      expect(await screen.findByLabelText(/26\/12\/2026/)).toBeInTheDocument();
    });
  });

  it("stores the reason in the shop's language, whatever the page speaks", async () => {
    const arabic = { me: { id: "u1", username: "m", display_name: "Mona", role: "clerk", permissions: CLERK, store: { ...STORE, default_locale: "ar" } } };
    renderAt("/stock/waste", routes, CLERK, arabic);
    await damagedSoap("Leaking");
    await record();
    await waitFor(() => expect(sent()[0]).toMatchObject({ movement_type: "damaged", reason: "يتسرّب" }));
    await damagedSoap("Other");
    await userEvent.type(screen.getByLabelText("What happened to it?"), "Fell down");
    await record();
    await waitFor(() => expect(sent()[1]).toMatchObject({ reason: "Fell down" }));
  });

  it("opens with the product that the stock page sends along, once", async () => {
    const view = renderAt("/else", routes, CLERK);
    await act(() => view.router.navigate("/stock/waste", { state: { product: { id: "p2", sku: "SOAP", name: { en: "Soap" }, unit_type: "each" } } }));
    expect(await form("Soap")).toBeInTheDocument();
    expect(screen.getByLabelText("How many pieces")).toHaveValue("");
    expect(view.router.state.location.state).toBeNull();
  });

  it("a code from memory is asked about again before anything is recorded", async () => {
    show();
    await scan("2002");
    await form("Soap");
    await press("Do not record");
    online = false;
    await scan("2002");
    expect(await form("Soap")).toHaveTextContent("From memory: no connection");
    await userEvent.click(screen.getByLabelText("Expired"));
    online = true;
    codes["2002"] = YOG;
    await act(async () => window.dispatchEvent(new Event("online")));
    await record();
    expect(await screen.findByText(/Code 2002 now means Yogurt/)).toBeInTheDocument();
    expect(sent()).toEqual([]);
    await press("It is right");
    await record();
    await waitFor(() => expect(sent()[0]).toMatchObject({ product_id: "p2" }));
  });
});
