import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { forgetCodes } from "../../lib/knownCodes";
import { PendingLinesHost } from "../../app/PendingLinesHost";
import { initI18n } from "../../i18n";
import { forgetPendingLines, lineQueue } from "../../lib/pendingLines";
import { renderAt, STORE } from "../products/testUtils";
import { order, orderLine, rice } from "../purchasing/testData";
import { offer, supply } from "../suppliers/testData";
import { fakeTabs } from "../../test/fakeTabs";
import { DifferencesPage } from "./DifferencesPage";
import { ReceivePage } from "./ReceivePage";
import { supplyKey } from "./receiptData";
import { difference, receipt, receiptLine } from "./testData";
import type { Difference, Receipt, StockScan } from "./types";
import { withoutIds } from "../../test/withoutIds";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
/** The time limits the page has set, to let one pass at once. */
const limits: { ms: number; pass: () => void }[] = [];
vi.mock("../../lib/timeoutSignal", () => ({
  timeoutSignal: (ms: number) => {
    const c = new AbortController();
    limits.push({ ms, pass: () => c.abort() });
    return c.signal;
  },
}));
/** A connection that hangs: only the time limit ends it. */
const hang = (init: ApiInit) =>
  new Promise((_, fail) => init.signal?.addEventListener("abort", () => fail(new ApiError(0, "network_error", "x"))));
const mocked = vi.mocked(apiFetch);

const CLERK = ["goods_in.receive", "catalogue.view"];
const MANAGER = [...CLERK, "costs.view", "goods_in.correct", "goods_in.no_order"];
const routes = (
  <>
    <Route path="/goods-in/:id" element={<><PendingLinesHost /><ReceivePage /></>} />
    <Route path="/goods-in/:id/differences" element={<><PendingLinesHost /><DifferencesPage /></>} />
    <Route path="/goods-in/new" element={<p>New delivery</p>} />
  </>
);
const SCANS: Record<string, StockScan> = {
  milk: { product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", track_expiry: false, quantity: 1, source: "barcode" },
  case: { product_id: "p1", sku: "MILK1", name: { en: "Milk" }, unit_type: "each", track_expiry: false, quantity: 24, source: "case" },
  yog: { product_id: "p3", sku: "YOG1", name: { en: "Yogurt" }, unit_type: "each", track_expiry: true, quantity: 1, source: "barcode" },
  rice: { product_id: "p2", sku: "RICE1", name: { en: "Rice" }, unit_type: "weight", track_expiry: false, quantity: null, source: "plu" },
};

/** What is printed on them: only digits are heard as a scan outside the scan box. */
const CODES: Record<string, string> = { milk: "60010018", case: "16001018", yog: "60010032", rice: "20000018" };
const meant = (code: string): StockScan | undefined => SCANS[Object.keys(CODES).find((k) => CODES[k] === code) ?? code];

let stored: Receipt;
let differences: Difference[];
let online: boolean;
let tabs: ReturnType<typeof fakeTabs>;
let uninstall = () => {};
type Extra = (path: string, init: ApiInit) => unknown;
function backend(extra: Extra = () => undefined) {
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    if (!online) throw new ApiError(0, "network_error", "x");
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    const json = init.json as Record<string, unknown>;
    if (path === "/api/stock/scan") {
      const found = meant(json.code as string);
      if (!found) throw new ApiError(404, "unknown_barcode", "x");
      return found as never;
    }
    if (path === "/api/goods-in/r1") return stored as never;
    if (path === "/api/goods-in/r1/differences") return { items: differences } as never;
    if (path === "/api/purchase-orders/o1") return order({ status: "sent", lines: [orderLine(), rice()] }) as never;
    if (path.endsWith("/supply")) return supply({ product_id: path.split("/")[3], suppliers: [offer({ pack_size: 24, pack_cost_minor: null })] }) as never;
    const line = /^\/api\/goods-in\/r1\/lines\/([^?]+)/.exec(path);
    if (line && init.method === "DELETE") {
      stored = { ...stored, lines: stored.lines.filter((l) => l.id !== line[1]) };
      return undefined as never;
    }
    if (line) {
      const { version, ...values } = json;
      const scan = Object.values(SCANS).find((s) => s.product_id === values.product_id)!;
      const made = receiptLine({ sku: scan.sku, name: scan.name, unit_type: scan.unit_type, track_expiry: scan.track_expiry, ...values, id: line[1], version: (version as number) + 1 });
      stored = { ...stored, lines: [...stored.lines.filter((l) => l.id !== made.id), made] };
      return made as never;
    }
    throw new Error(`unexpected ${init.method ?? "GET"} ${path}`);
  });
}
const puts = () => mocked.mock.calls.filter(([p, i]) => i?.method === "PUT" && p.includes("/lines/")).map(([p, i]) => ({ id: p.split("/").at(-1), body: i!.json as Record<string, unknown> }));
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const scanBox = () => screen.findByLabelText("Scan a barcode");
async function scan(name: string) {
  await userEvent.type(await scanBox(), `${CODES[name] ?? name}{Enter}`);
}
/** The scanner, wherever the focus is. */
const burst = (name: string) => userEvent.keyboard(`${CODES[name]}{Enter}`);
const pause = (ms: number) => act(() => new Promise((r) => setTimeout(r, ms)));
/** As a person does: Enter comes later than a scanner's would. */
const enter = async () => {
  await pause(230);
  await userEvent.keyboard("{Enter}");
};
const typeIn = async (label: string | RegExp, text: string) => {
  const field = await screen.findByLabelText(label);
  await userEvent.clear(field);
  await userEvent.type(field, text.replace("{Enter}", ""));
  if (text.endsWith("{Enter}")) await enter();
};
const typeDate = async (text: string) => {
  await userEvent.type(screen.getByLabelText("Day"), text);
  await enter();
};
/** An answer that comes when the test says so. */
function later<T>() {
  let answer!: (value: T) => void;
  const promise = new Promise<T>((r) => (answer = r));
  return { promise, answer };
}
const received = () => screen.findByRole("region", { name: "Received so far" });
const row = async (name: string) => within(await received()).findByRole("row", { name: new RegExp(name) });

// jsdom gives events the time of Date, which stands still here; a browser's own clock does not.
const stamp = (e: Event) => Object.defineProperty(e, "timeStamp", { value: performance.now() });
beforeAll(async () => {
  window.addEventListener("keydown", stamp, true);
  await initI18n("en");
});
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-25T10:00:00Z") });
  mocked.mockReset();
  sessionStorage.clear();
  stored = receipt();
  differences = [difference()];
  online = true;
  limits.length = 0;
  forgetCodes();
  tabs = fakeTabs();
  uninstall = tabs.install(); // as in a browser of today
  backend();
});
afterEach(() => {
  forgetPendingLines();
  uninstall();
  vi.useRealTimers();
});

describe("scanning", () => {
  it("a case barcode fills the pack count, and the box is ready again after saving", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    expect(await screen.findByLabelText("How many packs")).toHaveValue("1");
    expect(screen.getByLabelText("Pieces in one pack")).toHaveValue("24");
    await typeIn("How many packs", "2");
    expect(screen.getByText("= 48 pieces")).toBeInTheDocument();
    await userEvent.click(button("Save line"));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].body).toEqual({ version: 0, product_id: "p1", quantity: 48, damaged_quantity: 0, lot_code: null, expiry_date: null });
    expect(await scanBox()).toHaveFocus();
    expect(await scanBox()).toHaveValue("");
    expect(await row("Milk")).toHaveTextContent("Saved");
  });

  it("the same product again goes to its line, and one more pack is one tap", async () => {
    stored = receipt({ lines: [receiptLine({ quantity: 24 })] });
    renderAt("/goods-in/r1", routes, CLERK);
    await row("Milk");
    await scan("milk");
    expect(await screen.findByRole("heading", { name: "Milk is already on this delivery" })).toBeInTheDocument();
    expect(await scanBox()).toHaveFocus();
    await userEvent.click(button("Add 1 pack (12 pieces)"));
    await waitFor(() => expect(puts()).toMatchObject([{ id: "g1", body: { version: 1, quantity: 36 } }]));
    expect(await scanBox()).toHaveFocus(); // the scanner's Enter must not press the button again
  });

  it("a scan made while a button has the focus goes to the scan box, its Enter too", async () => {
    stored = receipt({ lines: [receiptLine({ quantity: 24 })] });
    renderAt("/goods-in/r1", routes, CLERK);
    (await screen.findByRole("button", { name: "Remove Milk" })).focus();
    await burst("yog");
    expect(await screen.findByRole("form", { name: "Yogurt" })).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("or a second line for another date", async () => {
    stored = receipt({ lines: [receiptLine({ id: "g3", product_id: "p3", name: { en: "Yogurt" }, track_expiry: true, expiry_date: "2027-01-05" })] });
    renderAt("/goods-in/r1", routes, CLERK);
    await row("Yogurt");
    await scan("yog");
    await userEvent.click(await screen.findByRole("button", { name: "New line with another date" }));
    await typeIn(/^How many (packs|pieces)$/, "2");
    await userEvent.type(screen.getByLabelText("Day"), "100227");
    await userEvent.click(button("Save line"));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0].id).not.toBe("g3");
    expect(puts()[0].body).toMatchObject({ version: 0, expiry_date: "2027-02-10" });
  });

  it("an unknown code says so, is shown nowhere else, and lets the clerk search", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("999");
    expect(await screen.findByText(/No product has the code 999/)).toBeInTheDocument();
    expect(screen.getByLabelText("Find a product by name")).toBeInTheDocument();
    expect(withoutIds({ ...sessionStorage })).not.toContain("999");
  });

  it("a code scanned into the quantity is not a quantity", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    await typeIn("How many packs", "96385074{Enter}");
    expect(await screen.findByText("This looks like a barcode. Type the quantity here.")).toBeInTheDocument();
    expect(puts()).toEqual([]);
  });

  it("weighed goods are typed in kg and sent in grams", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("rice");
    await typeIn("Weight in kg", "12.5{Enter}");
    await waitFor(() => expect(puts()).toMatchObject([{ body: { quantity: 12_500 } }]));
  });

  it("lists what the order still waits for; a tap receives it", async () => {
    stored = receipt({ lines: [receiptLine({ quantity: 12 })] });
    renderAt("/goods-in/r1", routes, CLERK);
    const toCome = () => screen.findByRole("region", { name: "Still to come" });
    await userEvent.click(await within(await toCome()).findByRole("button", { name: /Rice.*10\.000 kg/ }));
    await userEvent.click(await screen.findByRole("button", { name: /All that is still to come/ }));
    await userEvent.click(button("Save line"));
    await waitFor(() => expect(puts()).toMatchObject([{ body: { product_id: "p2", quantity: 10_000 } }]));
    await waitFor(async () => expect(within(await toCome()).queryByRole("button", { name: /Rice/ })).toBeNull());
    expect(within(await toCome()).getByRole("button", { name: /Milk.*24 pieces/ })).toBeInTheDocument();
  });
});

describe("many scans", () => {
  const form = (name: string) => screen.findByRole("form", { name });
  /** Every look-up takes this long. */
  const slow = (ms: number) =>
    backend((path, init) => (path === "/api/stock/scan" ? new Promise((r) => setTimeout(() => r(meant((init.json as { code: string }).code)), ms)) : undefined));

  it("three quick scans of a case on a slow connection are three packs, and never a quantity", async () => {
    slow(150);
    renderAt("/goods-in/r1", routes, CLERK);
    await scanBox();
    for (let i = 0; i < 3; i++) await burst("case");
    await waitFor(() => expect(screen.getByLabelText("How many packs")).toHaveValue("3"), { timeout: 3000 });
    expect(screen.getByText("Milk: now 72 pieces")).toBeInTheDocument();
    expect(puts()).toEqual([]);
    await userEvent.click(button("Save line"));
    await waitFor(() => expect(puts()).toMatchObject([{ body: { quantity: 72 } }]));
  });

  it("a scan while the quantity has the focus is a scan", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    const packs = await screen.findByLabelText("How many packs");
    await waitFor(() => expect(packs).toHaveFocus());
    await burst("case");
    await waitFor(() => expect(packs).toHaveValue("2"));
    expect(puts()).toEqual([]);
  });

  it("does not open a form over a code that is being typed", async () => {
    const answer = later<StockScan>();
    backend((path, init) => (path === "/api/stock/scan" && (init.json as { code: string }).code === CODES.case ? answer.promise : undefined));
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    fireEvent.change(await scanBox(), { target: { value: "ri" } });
    answer.answer(SCANS.case);
    await pause(500);
    expect(screen.queryByRole("form", { name: "Milk" })).toBeNull();
    expect(await scanBox()).toHaveFocus();
    expect(await scanBox()).toHaveValue("ri");
    expect(screen.getByText("Milk is waiting. Finish typing first.")).toBeInTheDocument();
    fireEvent.change(await scanBox(), { target: { value: "" } });
    expect(await form("Milk")).toBeInTheDocument();
  });

  it("another product saves an open case that needs nothing more", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    await form("Milk");
    await burst("rice");
    expect(await form("Rice")).toBeInTheDocument();
    expect(puts()).toMatchObject([{ body: { product_id: "p1", quantity: 24 } }]);
    expect(screen.getByText("Milk: 24 pieces added to the delivery")).toBeInTheDocument();
  });

  it("another product waits, and is named, while a date is missing; then it is its turn", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await typeIn(/^How many (packs|pieces)$/, "2");
    await pause(600);
    await burst("case");
    expect(await screen.findByText("Milk is waiting. Finish Yogurt first.")).toBeInTheDocument();
    expect(screen.getByLabelText(/^How many/)).toHaveValue("2");
    expect(puts()).toEqual([]);
    await typeDate("050327");
    expect(await form("Milk")).toBeInTheDocument();
    expect(puts()).toMatchObject([{ body: { product_id: "p3" } }]);
    expect(screen.queryByText(/is waiting/)).toBeNull();
  });

  it("what the clerk typed is not saved by the next scan", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("milk");
    await typeIn(/^How many (packs|pieces)$/, "1");
    await pause(600);
    await burst("rice");
    expect(await screen.findByText("Rice is waiting. Finish Milk first.")).toBeInTheDocument();
    expect(puts()).toEqual([]);
  });

  it("counts the scans of a product that is on the delivery already", async () => {
    stored = receipt({ lines: [receiptLine({ quantity: 24 })] });
    renderAt("/goods-in/r1", routes, CLERK);
    await row("Milk");
    for (let i = 0; i < 3; i++) await scan("case");
    await userEvent.click(await screen.findByRole("button", { name: "Add 3 packs (72 pieces)" }));
    await waitFor(() => expect(puts()).toMatchObject([{ id: "g1", body: { version: 1, quantity: 96 } }]));
  });

  it("an unknown code stays said when the next one is found", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("999");
    await scan("case");
    expect(await form("Milk")).toBeInTheDocument();
    expect(screen.getByText(/No product has the code 999/)).toBeInTheDocument();
    await userEvent.click(button("OK"));
    expect(screen.queryByText(/No product has the code 999/)).toBeNull();
  });

  it("a scan during a question waits for the answer to it", async () => {
    stored = receipt({ lines: [receiptLine()] });
    renderAt("/goods-in/r1", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "Remove Milk" }));
    await burst("rice");
    await pause(500);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Rice" })).toBeNull();
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Back" }));
    expect(await form("Rice")).toBeInTheDocument();
    expect(mocked.mock.calls.some(([, i]) => i?.method === "DELETE")).toBe(false);
  });
});

describe("scans that are not finished", () => {
  const lookUp = () => {
    const answer = later<StockScan>();
    backend((path) => (path === "/api/stock/scan" ? answer.promise : undefined));
    return answer;
  };
  const leaveTo = (name: string) => userEvent.click(screen.getByRole("link", { name }));

  it.each(["Check and finish", "Back to deliveries"])("%s asks while one is looked up, and says so", async (link) => {
    const answer = lookUp();
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await leaveTo(link);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("1 scan is still being looked up.");
    answer.answer(SCANS.yog);
    await waitFor(() => expect(dialog).toHaveTextContent("Scanned and waiting: Yogurt."));
    await userEvent.click(within(dialog).getByRole("button", { name: "Stay on this page" }));
    expect(await screen.findByRole("form", { name: "Yogurt" })).toBeInTheDocument();
  });

  it("does not leave by itself when the code turns out to be unknown", async () => {
    const wait = later<void>();
    backend((path) => (path === "/api/stock/scan" ? wait.promise.then(() => Promise.reject(new ApiError(404, "unknown_barcode", "x"))) : undefined));
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("999");
    await leaveTo("Check and finish");
    const dialog = await screen.findByRole("dialog");
    wait.answer();
    await pause(100);
    await userEvent.click(within(dialog).getByRole("button", { name: "Stay on this page" }));
    expect(screen.getByText(/No product has the code 999/)).toBeInTheDocument();
    await leaveTo("Check and finish"); // it was seen: nothing holds the clerk back
    expect(await screen.findByRole("heading", { name: "Check the delivery" })).toBeInTheDocument();
  });

  it("names the open line and what waits for it", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await screen.findByRole("form", { name: "Yogurt" });
    await scan("case");
    await screen.findByText("Milk is waiting. Finish Yogurt first.");
    await leaveTo("Check and finish");
    expect(await screen.findByRole("dialog")).toHaveTextContent(/Yogurt is not saved yet\..*Scanned and waiting: Milk\./);
  });

  it("says after a reload how many were lost", async () => {
    lookUp();
    const { unmount } = renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await scan("case");
    const kept = { ...sessionStorage };
    expect(JSON.stringify(kept)).not.toMatch(/60010032|16001018/);
    unmount();
    forgetPendingLines();
    for (const [k, v] of Object.entries(kept)) sessionStorage.setItem(k, v as string);
    renderAt("/goods-in/r1", routes, CLERK);
    expect(await screen.findByText(/2 scans were lost/)).toBeInTheDocument();
    await userEvent.click(button("OK"));
    expect(screen.queryByText(/scans were lost/)).toBeNull();
    expect(sessionStorage.length).toBe(0);
  });

  it("are named when a colleague finishes the delivery meanwhile", async () => {
    const { queryClient } = renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await typeIn(/^How many (packs|pieces)$/, "2");
    stored = receipt({ status: "posted", number: "GR-000001", posted_at: "2026-12-25T10:00:00Z" });
    await act(() => queryClient.invalidateQueries({ queryKey: ["goods-in"] }));
    await screen.findByRole("heading", { name: /GR-000001/ });
    expect(screen.getByText(/Yogurt is not saved yet\./)).toBeInTheDocument();
  });
});

describe("a quantity that can hardly be right", () => {
  const question = (name: string) => screen.findByRole("dialog", { name });

  it("more than five times what is expected is asked about first", async () => {
    renderAt("/goods-in/r1", routes, CLERK); // the order waits for 36
    await scan("case");
    await typeIn("How many packs", "7{Enter}"); // 168 of 36: four times, fine
    await waitFor(() => expect(puts()).toHaveLength(1));
    stored = receipt();
    await userEvent.click(await screen.findByRole("button", { name: "Change Milk" }));
    await typeIn(/^How many (packs|pieces)$/, "16{Enter}"); // 16 × 12, the pack of the line
    const dialog = await question("Is 192 pieces right?");
    expect(dialog).toHaveTextContent("Milk");
    expect(puts()).toHaveLength(1);
    await userEvent.click(within(dialog).getByRole("button", { name: "Back" }));
    expect(screen.getByLabelText(/^How many (packs|pieces)$/)).toHaveValue("16");
    await userEvent.click(button("Save line"));
    await userEvent.click(within(await question("Is 192 pieces right?")).getByRole("button", { name: "Yes, save it" }));
    await waitFor(() => expect(puts()).toHaveLength(2));
    expect(await scanBox()).toHaveFocus();
  });

  it("more than 10,000 pieces, also without an order, and when packs are added", async () => {
    stored = receipt({ order_id: null, order_number: null, lines: [receiptLine({ quantity: 9_996 })] });
    renderAt("/goods-in/r1", routes, CLERK);
    await row("Milk");
    await scan("case");
    await userEvent.click(await screen.findByRole("button", { name: "Add 1 pack (24 pieces)" }));
    await userEvent.click(within(await question("Is 10,020 pieces right?")).getByRole("button", { name: "Yes, save it" }));
    await waitFor(() => expect(puts()).toMatchObject([{ body: { quantity: 10_020 } }]));
  });

  it("weights are judged in kilograms", async () => {
    renderAt("/goods-in/r1", routes, CLERK); // 10 kg expected
    await scan("rice");
    await typeIn("Weight in kg", "95{Enter}");
    await waitFor(() => expect(puts()).toHaveLength(1));
    await userEvent.click(await screen.findByRole("button", { name: "Change Rice" }));
    await typeIn("Weight in kg", "101{Enter}");
    expect(await question("Is 101.000 kg right?")).toBeInTheDocument();
  });

  it("without an order over 1,000 kg", async () => {
    stored = receipt({ order_id: null, order_number: null });
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("rice");
    await typeIn("Weight in kg", "1000{Enter}");
    await waitFor(() => expect(puts()).toHaveLength(1));
    await userEvent.click(await screen.findByRole("button", { name: "Change Rice" }));
    await typeIn("Weight in kg", "1000.5{Enter}");
    expect(await question("Is 1,000.500 kg right?")).toBeInTheDocument();
  });
});

describe("the scan box", () => {
  it("takes its whole text on Enter, however slowly the keys came", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    const box = await scanBox();
    await userEvent.type(box, "ca");
    await pause(160);
    await userEvent.keyboard("se");
    await enter();
    expect(await screen.findByRole("form", { name: "Milk" })).toBeInTheDocument();
    expect(await scanBox()).toHaveValue("");
  });

  it("a piece scanned into a form that was opened by a tap is counted", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await userEvent.click(await within(await screen.findByRole("region", { name: "Still to come" })).findByRole("button", { name: /Milk/ }));
    await screen.findByRole("form", { name: "Milk" });
    await pause(100);
    await burst("milk");
    await waitFor(() => expect(screen.getByLabelText("How many packs")).toHaveValue("1"));
    expect(screen.getByText("Milk: now 12 pieces")).toBeInTheDocument();
  });

  it("a product by weight scanned again before its weight is typed says what is missing", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("rice");
    await screen.findByRole("form", { name: "Rice" });
    await scan("rice");
    expect(await screen.findByText(/Enter its weight here/)).toBeInTheDocument();
    await typeIn("Weight in kg", "5{Enter}");
    await waitFor(() => expect(puts()).toHaveLength(1));
    await pause(400);
    expect(screen.queryByRole("heading", { name: /already on this delivery/ })).toBeNull();
  });
});

describe("expiry dates", () => {
  it("asks for a date only when the product tracks it", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("milk");
    await screen.findByLabelText(/^How many (packs|pieces)$/);
    expect(screen.queryByLabelText("Day")).toBeNull();
    expect(button("Add date")).toBeInTheDocument();
    await userEvent.click(button("Close without saving"));
    await scan("yog");
    expect(await screen.findByLabelText("Day")).toBeInTheDocument();
    await typeIn(/^How many (packs|pieces)$/, "2{Enter}");
    expect(await screen.findByText("This product needs its use-by date")).toBeInTheDocument();
    expect(screen.getByLabelText("Day")).toHaveFocus();
    expect(puts()).toEqual([]);
  });

  it("moves on from day to month to year, and takes a year of two digits", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await typeIn(/^How many (packs|pieces)$/, "2");
    await userEvent.type(screen.getByLabelText("Day"), "0503");
    expect(screen.getByLabelText("Year")).toHaveFocus();
    await userEvent.keyboard("27");
    await enter();
    await waitFor(() => expect(puts()).toMatchObject([{ body: { expiry_date: "2027-03-05" } }]));
  });

  it.each([["271226", "very close"], ["050530", "more than two years away"]])("%s: asks once whether the date is right", async (typed, said) => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await typeIn(/^How many (packs|pieces)$/, "2");
    await typeDate(typed);
    expect(await screen.findByText(new RegExp(said))).toBeInTheDocument();
    expect(puts()).toEqual([]);
    await userEvent.click(button("Save with this date"));
    await waitFor(() => expect(puts()).toHaveLength(1));
  });

  it("goods past their date can be recorded as damaged, and in no other way", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await userEvent.click(await screen.findByRole("radio", { name: "Pieces" }));
    await typeIn("How many pieces", "6");
    await typeDate("241226");
    expect(await screen.findByText(/has already passed/)).toBeInTheDocument();
    expect(puts()).toEqual([]);
    await userEvent.click(button("Record as damaged"));
    await waitFor(() => expect(puts()).toMatchObject([{ body: { quantity: 0, damaged_quantity: 6, expiry_date: "2026-12-24" } }]));
  });
});

describe("a connection that comes and goes", () => {
  it("keeps an offline line, shows it, and sends it once with the same id", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    await screen.findByLabelText("How many packs");
    online = false;
    await userEvent.click(button("Save line"));
    expect(await row("Milk")).toHaveTextContent("Not saved yet");
    expect(screen.getByText("1 line not saved yet")).toBeInTheDocument();
    expect(await scanBox()).toHaveFocus();
    online = true;
    act(() => void window.dispatchEvent(new Event("online")));
    await waitFor(async () => expect(await row("Milk")).toHaveTextContent(/Saved$|Saved/));
    const sent = puts();
    expect(new Set(sent.map((p) => p.id)).size).toBe(1);
    expect(stored.lines).toHaveLength(1);
    expect(screen.queryByText(/not saved yet/i)).toBeNull();
    await act(() => new Promise((r) => setTimeout(r, 50)));
    expect(puts()).toHaveLength(sent.length);
  });

  describe("a code from memory", () => {
    /** Rice was scanned before; now the connection is gone. */
    async function offlineAgain(name: string, permissions = CLERK) {
      const first = renderAt("/goods-in/r1", routes, permissions);
      await scan(name);
      await screen.findByRole("form");
      await userEvent.click(button("Close without saving"));
      first.unmount();
      const second = renderAt("/goods-in/r1", routes, permissions);
      await row("Rice");
      online = false;
      return second;
    }
    const back = () => {
      online = true;
      act(() => void window.dispatchEvent(new Event("online")));
    };
    const asked = () => mocked.mock.calls.filter(([p]) => p === "/api/stock/scan").length;
    beforeEach(() => {
      stored = receipt({ order_id: null, order_number: null, lines: [receiptLine({ id: "g2", product_id: "p2", name: { en: "Rice" }, unit_type: "weight" })] });
    });

    it("says so, is never saved by itself, and is checked when the connection is back", async () => {
      await offlineAgain("case");
      await scan("case");
      const form = await screen.findByRole("form", { name: "Milk" });
      expect(form).toHaveTextContent("From memory: no connection");
      await scan("rice");
      // Rice was never looked up, so it cannot be found; Milk is still open
      expect(await screen.findByText(/could not be looked up/)).toBeInTheDocument();
      await userEvent.click(button("Save line"));
      expect(await row("Milk")).toHaveTextContent("From memory, not checked yet");
      await userEvent.click(screen.getByRole("link", { name: "Check and finish" }));
      expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
      const before = asked();
      back();
      await waitFor(() => expect(asked()).toBe(before + 1));
      await waitFor(async () => expect(await screen.findByRole("button", { name: "Finish delivery" })).toBeEnabled());
    });

    it.each([
      ["another product", { ...SCANS.yog, source: "case" as const, quantity: 24 }, "now means Yogurt"],
      ["another pack size", { ...SCANS.case, quantity: 12 }, "a pack of 12 pieces, not 24 pieces"],
      ["nothing any more", null, "no product has it any more"],
    ])("%s has to be looked at before finishing", async (_, now, text) => {
      await offlineAgain("case");
      await scan("case");
      await screen.findByRole("form", { name: "Milk" });
      await userEvent.click(button("Save line"));
      await row("Milk");
      backend((path) => {
        if (path !== "/api/stock/scan") return undefined;
        if (now === null) throw new ApiError(404, "unknown_barcode", "x");
        return now;
      });
      back();
      await waitFor(async () => expect(await row("Milk")).toHaveTextContent(text));
      expect(await row("Milk")).toHaveTextContent("Needs your attention");
      await userEvent.click(screen.getByRole("link", { name: "Check and finish" }));
      expect(await screen.findByRole("button", { name: "Finish delivery" })).toBeDisabled();
      expect(screen.getByText(/1 line needs your attention/)).toBeInTheDocument();
      await userEvent.click(screen.getByRole("link", { name: "Back to receiving" }));
      await userEvent.click(await screen.findByRole("button", { name: "The line is right" }));
      await userEvent.click(screen.getByRole("link", { name: "Check and finish" }));
      await waitFor(async () => expect(await screen.findByRole("button", { name: "Finish delivery" })).toBeEnabled());
    });

    it("a line that a colleague removed does not hold up finishing", async () => {
      await offlineAgain("case");
      await scan("case");
      await screen.findByRole("form", { name: "Milk" });
      await userEvent.click(button("Save line"));
      await row("Milk");
      backend((path) => {
        if (path === "/api/stock/scan") throw new ApiError(500, "internal_error", "x"); // not checked yet
        return undefined;
      });
      back();
      await waitFor(async () => expect(await row("Milk")).toHaveTextContent("Saved"));
      expect(await row("Milk")).toHaveTextContent("From memory, not checked yet");
      stored = { ...stored, lines: stored.lines.filter((l) => l.product_id === "p2") };
      await userEvent.click(screen.getByRole("link", { name: "Check and finish" }));
      await waitFor(async () => expect(await screen.findByRole("button", { name: "Finish delivery" })).toBeEnabled());
      expect(lineQueue("u1", "r1").snapshot().checks).toEqual([]);
    });

    it("changing the line it belongs to does not make it certain", async () => {
      stored = receipt({ order_id: null, order_number: null, lines: [...stored.lines, receiptLine({ quantity: 24 })] });
      renderAt("/goods-in/r1", routes, CLERK);
      await row("Milk");
      await scan("case");
      await userEvent.click(await screen.findByRole("button", { name: "Close" }));
      online = false;
      await scan("case");
      const panel = (await screen.findByRole("heading", { name: "Milk is already on this delivery" })).parentElement!;
      await userEvent.click(within(panel).getByRole("button", { name: "Change" }));
      expect(await screen.findByRole("form", { name: "Milk" })).toHaveTextContent("From memory: no connection");
      await userEvent.click(button("Save line"));
      expect(await row("Milk")).toHaveTextContent("From memory, not checked yet");
    });

    it("is not used when the server answers, and forgotten when it no longer knows the code", async () => {
      const { unmount } = await offlineAgain("case");
      online = true;
      let status = 500;
      backend((path) => {
        if (path !== "/api/stock/scan") return undefined;
        throw new ApiError(status, status === 404 ? "unknown_barcode" : "internal_error", "x");
      });
      await scan("case");
      await screen.findByText(/16001018/);
      expect(screen.queryByRole("form", { name: "Milk" })).toBeNull();
      status = 404;
      await scan("case");
      await screen.findByText(/No product has the code 16001018/);
      online = false;
      await scan("case");
      expect(await screen.findByText(/No connection, so the code 16001018/)).toBeInTheDocument();
      unmount();
    });

    it.each([
      ["another user", { id: "u9" }, 0],
      ["after eight hours", {}, 8.1],
    ])("%s: it is not there", async (_, me, hours) => {
      (await offlineAgain("case")).unmount();
      online = true;
      vi.setSystemTime(Date.now() + hours * 3_600_000);
      const user = { id: "u1", username: "m", display_name: "Mona", role: "manager", permissions: CLERK, store: STORE, ...me };
      renderAt("/goods-in/r1", routes, CLERK, { me: user });
      await row("Rice");
      online = false;
      await scan("case");
      expect(await screen.findByText(/No connection, so the code/)).toBeInTheDocument();
    });
  });

  it("finds a code it has seen without a connection, also after another page", async () => {
    const { unmount } = renderAt("/goods-in/r1", routes, CLERK);
    await scan("rice");
    await screen.findByRole("form", { name: "Rice" });
    await userEvent.click(button("Close without saving"));
    unmount();
    renderAt("/goods-in/r1", routes, CLERK);
    await scanBox();
    online = false;
    await scan("rice");
    expect(await screen.findByRole("form", { name: "Rice" })).toBeInTheDocument();
  });

  it("shows a colleague's values beside mine and lets the clerk choose", async () => {
    stored = receipt({ lines: [receiptLine()] });
    renderAt("/goods-in/r1", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "Change Milk" }));
    const theirs = receiptLine({ version: 2, quantity: 24 });
    backend((_, init) => {
      if (init.method === "PUT" && (init.json as { version: number }).version === 1) {
        stored = receipt({ lines: [theirs] });
        throw new ApiError(409, "line_changed", "x", { line: theirs });
      }
      return undefined;
    });
    await typeIn("How many packs", "3{Enter}");
    expect(await row("Milk")).toHaveTextContent("Needs your attention");
    await userEvent.click(button("Compare"));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("row", { name: /Quantity/ })).toHaveTextContent(/2 × 12.*24 pieces.*3 × 12.*36 pieces/);
    await userEvent.click(within(dialog).getByRole("button", { name: "Save mine instead" }));
    await waitFor(() => expect(puts().at(-1)!.body).toMatchObject({ version: 2, quantity: 36 }));
  });

  it("a line a colleague removed can be added again", async () => {
    stored = receipt({ lines: [receiptLine()] });
    renderAt("/goods-in/r1", routes, CLERK);
    await userEvent.click(await screen.findByRole("button", { name: "Change Milk" }));
    backend((path, init) => {
      if (init.method === "PUT" && path.endsWith("/g1")) throw new ApiError(409, "line_deleted", "x");
      return undefined;
    });
    await typeIn("How many packs", "3{Enter}");
    expect(await screen.findByText("A colleague removed this line")).toBeInTheDocument();
    await userEvent.click(button("Add it again"));
    await waitFor(() => expect(puts().at(-1)!.body).toMatchObject({ version: 0, quantity: 36 }));
    expect(puts().at(-1)!.id).not.toBe("g1");
  });

  it("my own save, confirmed while I edit the line again, is not a colleague's", async () => {
    stored = receipt({ lines: [receiptLine({ quantity: 24 })] });
    const first = later<unknown>();
    let held = true;
    renderAt("/goods-in/r1", routes, CLERK);
    await row("Milk");
    backend((_, init) => {
      if (init.method !== "PUT") return undefined;
      const { version, quantity } = init.json as { version: number; quantity: number };
      if (version !== stored.lines[0].version) throw new ApiError(409, "line_changed", "x", { line: stored.lines[0] });
      stored = receipt({ lines: [receiptLine({ version: version + 1, quantity })] });
      return held ? first.promise : stored.lines[0];
    });
    await scan("milk");
    await userEvent.click(await screen.findByRole("button", { name: "Add 1 pack (12 pieces)" }));
    await userEvent.click(button("Change Milk"));
    await typeIn("How many packs", "5");
    held = false;
    first.answer(stored.lines[0]);
    await waitFor(async () => expect(await row("Milk")).toHaveTextContent("Saved"));
    await userEvent.click(button("Save line"));
    await waitFor(() => expect(puts().at(-1)!.body).toMatchObject({ version: 2, quantity: 60 }));
    await pause(50);
    expect(screen.queryByText("Needs your attention")).toBeNull();
  });

  it("keeps a half-typed line over a reload, without its cost", async () => {
    const { unmount } = renderAt("/goods-in/r1", routes, MANAGER);
    await scan("case");
    await typeIn("How many packs", "7");
    await typeIn("Cost of one pack", "987.65");
    const kept = { ...sessionStorage };
    expect(Object.keys(kept)).toHaveLength(1);
    expect(withoutIds(kept)).not.toMatch(/987|cost_minor|Acme/);
    unmount(); // a reload does not run this, so the storage is put back as it was
    forgetPendingLines();
    for (const [k, v] of Object.entries(kept)) sessionStorage.setItem(k, v as string);
    renderAt("/goods-in/r1", routes, MANAGER);
    expect(await screen.findByLabelText("How many packs")).toHaveValue("7");
    expect(screen.getByText(/You had not saved this line/)).toBeInTheDocument();
    expect(screen.getByText(/The cost you typed was not kept/)).toBeInTheDocument();
    await userEvent.click(button("Close without saving"));
    expect(sessionStorage.length).toBe(0);
  });

  it("says so when the browser cannot keep the lines", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    await screen.findByLabelText("How many packs");
    const full = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    online = false;
    await userEvent.click(button("Save line"));
    expect(await screen.findByText(/These lines are not kept if you close this page/)).toBeInTheDocument();
    full.mockRestore();
  });

  it("a second tab says that the delivery is open elsewhere, and can go on with it", async () => {
    void tabs.locks.request("pending-lines:u1:r1", { ifAvailable: true }, () => new Promise(() => {}));
    const other = new tabs.BroadcastChannel("pending-lines:u1:r1");
    other.onmessage = ({ data }) => {
      const m = data as { kind: string; from: string };
      if (m.kind === "who") other.postMessage({ kind: "held", to: m.from });
      if (m.kind === "give") {
        tabs.freeLocks();
        other.postMessage({ kind: "given", to: m.from, all: { lines: [], draft: null, mine: new Map(), costLost: [] } });
      }
    };
    renderAt("/goods-in/r1", routes, CLERK);
    expect(await screen.findByText(/open in another tab/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Scan a barcode")).toBeNull();
    await userEvent.click(button("Go on here"));
    expect(await scanBox()).toBeInTheDocument();
  });

  it("says that another tab may have it when that one does not answer, and can still go on", async () => {
    void tabs.locks.request("pending-lines:u1:r1", { ifAvailable: true }, () => new Promise(() => {})).catch(() => {});
    renderAt("/goods-in/r1", routes, CLERK);
    expect(await screen.findByText(/may be open in another tab/, {}, { timeout: 5000 })).toBeInTheDocument();
    await userEvent.click(button("Use it here"));
    expect(await scanBox()).toBeInTheDocument();
  }, 10_000);

  it("puts lines with a problem first, then the newest", async () => {
    stored = receipt({
      lines: [
        receiptLine({ id: "a", name: { en: "First" } }),
        receiptLine({ id: "b", name: { en: "Undated" }, track_expiry: true }),
        receiptLine({ id: "c", name: { en: "Last" }, damaged_quantity: 2 }),
      ],
    });
    renderAt("/goods-in/r1", routes, CLERK);
    await row("Last");
    const rows = within(await received()).getAllByRole("row").slice(1);
    expect(rows.map((r) => /First|Undated|Last/.exec(r.textContent!)![0])).toEqual(["Undated", "Last", "First"]);
    // on a phone the empty ones are left out (base.css)
    expect(within(rows[2]).getAllByRole("cell").filter((c) => c.classList.contains("cell--empty"))).toHaveLength(2);
    expect(within(rows[1]).getAllByRole("cell").filter((c) => c.classList.contains("cell--empty"))).toHaveLength(1);
  });

  it("does not finish while a line is not confirmed", async () => {
    stored = receipt({ lines: [receiptLine({ id: "g2", product_id: "p2", name: { en: "Rice" }, unit_type: "weight" })] });
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    await screen.findByLabelText("How many packs");
    backend((_, init) => {
      if (init.method === "PUT") throw new ApiError(0, "network_error", "x");
      return undefined;
    });
    await userEvent.click(button("Save line"));
    await row("Milk");
    await userEvent.click(screen.getByRole("link", { name: "Check and finish" }));
    expect(await screen.findByText(/1 line not saved yet/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Finish delivery" })).toBeDisabled();
  });
});

describe("costs", () => {
  it("a clerk sees no cost and sends none", async () => {
    stored = receipt({ lines: [receiptLine({ pack_cost_minor: null, cost_source: null, cost_missing: null })] });
    renderAt("/goods-in/r1", routes, CLERK);
    await row("Milk");
    await userEvent.click(button("Change Milk"));
    await screen.findByLabelText("How many packs");
    expect(document.body).not.toHaveTextContent(/cost/i);
    await typeIn("How many packs", "3{Enter}");
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(Object.keys(puts()[0].body).join()).not.toMatch(/cost|pack/);
  });

  it("a manager sees where a cost is from, that one is missing, and a big change", async () => {
    stored = receipt({
      lines: [receiptLine(), receiptLine({ id: "g2", product_id: "p2", name: { en: "Rice" }, unit_type: "weight", pack_size: 5000, pack_cost_minor: null, cost_source: null, cost_missing: true })],
    });
    renderAt("/goods-in/r1", routes, MANAGER);
    expect(await row("Milk")).toHaveTextContent(/\$6\.00.*from the order/);
    expect(await row("Rice")).toHaveTextContent("cost missing");
    await userEvent.click(button("Change Milk"));
    await typeIn("Cost of one pack", "6.50");
    expect(screen.queryByText(/more than before/)).toBeNull();
    await typeIn("Cost of one pack", "7.20");
    expect(await screen.findByText("20% more than before ($6.00)")).toBeInTheDocument();
    await userEvent.click(button("Save line"));
    await waitFor(() => expect(puts()[0].body).toMatchObject({ pack_size: 12, pack_cost_minor: 720 }));
  });
});

describe("finishing", () => {
  it("says the differences in words and what happens to the order", async () => {
    differences = [
      difference({ received_now: 24, damaged: 2, short: 12 }),
      difference({ product_id: "p2", name: { en: "Rice" }, unit_type: "weight", ordered: 10_000, received_now: 12_000, over: 2000 }),
      difference({ product_id: "p4", name: { en: "Salt" }, not_ordered: true, ordered: 0, received_now: 5, over: 5 }),
    ];
    stored = receipt({ lines: [receiptLine({ quantity: 24 })] });
    const posted = receipt({ status: "posted", number: "GR-000001", posted_at: "2026-12-25T10:00:00Z", lines: stored.lines });
    backend((path, init) => {
      if (path !== "/api/goods-in/r1/post" || init.method !== "POST") return undefined;
      stored = posted;
      return { receipt: posted, differences };
    });
    renderAt("/goods-in/r1/differences", routes, CLERK);
    expect(await screen.findByRole("row", { name: /Milk/ })).toHaveTextContent(/12 pieces short.*2 pieces damaged/);
    expect(screen.getByRole("row", { name: /Rice/ })).toHaveTextContent("2.000 kg extra");
    expect(screen.getByRole("row", { name: /Salt/ })).toHaveTextContent("Not ordered");
    await waitFor(() => expect(button("Finish delivery")).toBeEnabled());
    await userEvent.click(button("Finish delivery"));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Order PO-000001 stays open for what is still missing.");
    await userEvent.click(within(dialog).getByRole("button", { name: "Finish delivery" }));
    expect(await screen.findByRole("heading", { name: /GR-000001/ })).toBeInTheDocument();
  });

  const finishButton = async () => {
    await waitFor(async () => expect(await screen.findByRole("button", { name: "Finish delivery" })).toBeEnabled());
    return button("Finish delivery");
  };
  const finish = async () => {
    await userEvent.click(await finishButton());
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Finish delivery" }));
  };
  const posts = () => mocked.mock.calls.filter(([p]) => p.endsWith("/post")).map(([, i]) => i!.json);

  it("while it is being finished the page takes no lines, and one that was on its way is not lost", async () => {
    stored = receipt({ lines: [receiptLine()] });
    const answer = later<unknown>();
    const done = receipt({ status: "posted", number: "GR-000001", posted_at: "2026-12-25T10:00:00Z", lines: stored.lines });
    backend((path, init) => {
      if (path.endsWith("/post")) return answer.promise;
      if (init.method === "PUT") throw stored.status === "posted" ? new ApiError(409, "receipt_posted", "x") : new ApiError(0, "network_error", "x");
      return undefined;
    });
    renderAt("/goods-in/r1/differences", routes, CLERK);
    await finish();
    expect(posts()).toEqual([{ lines: [{ id: "g1", version: 1 }] }]);
    await userEvent.click(screen.getByRole("link", { name: "Back to receiving" }));
    expect(await screen.findByText(/This delivery is being finished/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change Milk" })).toBeNull();
    await scan("rice");
    expect(await screen.findByText("Rice was not taken: the delivery is being finished.")).toBeInTheDocument();
    expect(screen.queryByRole("form")).toBeNull();
    act(() => void lineQueue("u1", "r1").put({ id: "p3", name: { en: "Yogurt" }, unit_type: "each", track_expiry: false }, { product_id: "p3", quantity: 7, damaged_quantity: 0, lot_code: null, expiry_date: null }));
    stored = done;
    answer.answer({ receipt: done, differences: [] });
    const left = await screen.findByRole("region", { name: "Not in this delivery" });
    expect(left).toHaveTextContent(/Yogurt.*7 pieces/);
    await waitFor(() => expect(within(left).getByRole("button", { name: "I have noted it" })).toBeInTheDocument());
    expect(left).toHaveTextContent(/Receive them as another delivery/);
  });

  it("shows what changed since the clerk looked, and posts only what was seen", async () => {
    stored = receipt({ lines: [receiptLine(), receiptLine({ id: "g2", product_id: "p2", name: { en: "Rice" }, unit_type: "weight", quantity: 5000 })] });
    let answers = 0;
    backend((path) => {
      if (!path.endsWith("/post")) return undefined;
      if (answers++ > 0) return { receipt: (stored = { ...stored, status: "posted", number: "GR-000001", posted_at: "2026-12-25T10:00:00Z" }), differences: [] };
      // a colleague was faster by a moment
      stored = receipt({ lines: [receiptLine({ version: 2, quantity: 36 }), receiptLine({ id: "g3", product_id: "p3", name: { en: "Yogurt" }, quantity: 4 })] });
      throw new ApiError(409, "receipt_lines_changed", "x");
    });
    renderAt("/goods-in/r1/differences", routes, CLERK);
    await finish();
    const changes = await screen.findByRole("alert");
    expect(changes).toHaveTextContent(/The delivery changed/);
    expect(changes).toHaveTextContent("Milk: 12 pieces → 36 pieces");
    expect(changes).toHaveTextContent("Added: Yogurt, 4 pieces");
    expect(changes).toHaveTextContent("Removed: Rice, 5.000 kg");
    await finish();
    expect(await screen.findByRole("heading", { name: /GR-000001/ })).toBeInTheDocument();
    expect(posts()).toEqual([
      { lines: [{ id: "g1", version: 1 }, { id: "g2", version: 1 }] },
      { lines: [{ id: "g1", version: 2 }, { id: "g3", version: 1 }] },
    ]);
  });

  it("a finish that hangs ends after its time limit, also if nothing else answers either", async () => {
    stored = receipt({ lines: [receiptLine()] });
    let dead = false;
    backend((path, init) => {
      if (path.endsWith("/post")) {
        dead = true;
        return hang(init);
      }
      return dead && init.method === undefined ? hang(init) : undefined;
    });
    renderAt("/goods-in/r1/differences", routes, CLERK);
    await finish();
    await userEvent.click(screen.getByRole("link", { name: "Back to receiving" }));
    expect(await screen.findByText(/This delivery is being finished/)).toBeInTheDocument();
    act(() => limits.find((l) => l.ms >= 60_000)!.pass());
    expect(await screen.findByText(/The delivery may be finished/)).toBeInTheDocument();
    expect(screen.queryByText(/This delivery is being finished/)).toBeNull();
    await scan("yog");
    expect(await screen.findByRole("form", { name: "Yogurt" })).toBeInTheDocument();
  });

  it("and on the page itself Finish can be pressed again", async () => {
    stored = receipt({ lines: [receiptLine()] });
    backend((path, init) => (path.endsWith("/post") ? hang(init) : undefined));
    renderAt("/goods-in/r1/differences", routes, CLERK);
    await finish();
    act(() => limits.find((l) => l.ms >= 60_000)!.pass());
    expect(await screen.findByText(/nothing is recorded twice/)).toBeInTheDocument();
    expect(await finishButton()).toBeEnabled();
  });

  it("every read of the page has a time limit, and a failed look says why", async () => {
    stored = receipt({ lines: [receiptLine()] });
    renderAt("/goods-in/r1/differences", routes, CLERK);
    const click = await finishButton();
    stored = receipt({ lines: [receiptLine({ version: 2, quantity: 36 })] });
    await userEvent.click(click);
    await screen.findByText("Milk: 12 pieces → 36 pieces");
    online = false; // and the second look fails
    await userEvent.click(await finishButton());
    expect(await screen.findByText(/Could not reach the server/)).toBeInTheDocument();
    for (const [path, init] of mocked.mock.calls) if (/goods-in\/r1(\/differences)?$|purchase-orders/.test(path)) expect(init?.signal, path).toBeDefined();
  });

  it("notices such a change before it asks", async () => {
    stored = receipt({ lines: [receiptLine()] });
    renderAt("/goods-in/r1/differences", routes, CLERK);
    const click = await finishButton();
    stored = receipt({ lines: [receiptLine({ version: 2, quantity: 36 })] });
    await userEvent.click(click);
    expect(await screen.findByRole("alert")).toHaveTextContent("Milk: 12 pieces → 36 pieces");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(posts()).toEqual([]);
  });

  it("already_expired names the lines and offers to record them as damaged", async () => {
    stored = receipt({ lines: [receiptLine({ track_expiry: true, expiry_date: "2026-12-25" })] });
    backend((path) => {
      if (path !== "/api/goods-in/r1/post") return undefined;
      throw new ApiError(422, "already_expired", "x", { line_ids: ["g1"] });
    });
    renderAt("/goods-in/r1/differences", routes, CLERK);
    await waitFor(async () => expect(await screen.findByRole("button", { name: "Finish delivery" })).toBeEnabled());
    await userEvent.click(button("Finish delivery"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Finish delivery" }));
    await userEvent.click(await screen.findByRole("button", { name: "Record as damaged: Milk" }));
    await waitFor(() => expect(puts()).toMatchObject([{ id: "g1", body: { version: 1, quantity: 0, damaged_quantity: 12, expiry_date: "2026-12-25" } }]));
  });
});

describe("a finished delivery", () => {
  const correction = {
    id: "k1", quantity: 10, pack_size: 12, pack_cost_minor: 600, cost_missing: false, lot_code: null, expiry_date: null, batch_id: null,
    reason: "Two were missing", corrected_by_id: "u1", corrected_by_name: "Mona", corrected_at: "2026-12-25T09:00:00Z",
    average_replayed: false, counted_since: { number: "SC-000002" },
  };
  const done = (over = {}) => receipt({ status: "posted", number: "GR-000001", posted_at: "2026-12-24T10:00:00Z", lines: [receiptLine(over)] });

  it("shows what was posted, what is true now, who, when and why", async () => {
    stored = done({ corrections: [correction], effective: { ...correction } });
    renderAt("/goods-in/r1", routes, MANAGER);
    const line = await screen.findByRole("row", { name: /Milk/ });
    expect(line).toHaveTextContent(/10 pieces.*was 12 pieces/);
    const list = screen.getByRole("region", { name: "Corrections" });
    expect(list).toHaveTextContent(/Mona/);
    expect(list).toHaveTextContent("Two were missing");
    expect(list).toHaveTextContent("Stock unchanged: counted since in SC-000002");
    expect(list).toHaveTextContent("Average cost not recalculated");
    expect(screen.getByText(/Receive it as another delivery/)).toBeInTheDocument();
  });

  it("a correction needs a reason, shows its effect, and a repeat says it was recorded before", async () => {
    stored = done();
    let answers = 0;
    backend((path, init) => {
      if (!path.endsWith("/correct")) return undefined;
      if (answers++ === 0) throw new ApiError(0, "network_error", "x");
      expect(init.json).toMatchObject({ quantity: 10, reason: "Two were missing" });
      stored = done({ corrections: [correction], effective: { ...correction } });
      return { receipt: stored, differences: [], replayed_at: "2026-12-25T09:00:00Z" };
    });
    renderAt("/goods-in/r1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Correct Milk" }));
    await typeIn("Pieces that really came, good ones", "10");
    expect(screen.getByText(/Stock goes down by 2 pieces/)).toBeInTheDocument();
    await userEvent.click(button("Save the correction"));
    expect(await screen.findByText("A reason is required")).toBeInTheDocument();
    expect(mocked.mock.calls.filter(([p]) => p.endsWith("/correct"))).toEqual([]);
    await typeIn("Reason", "Two were missing");
    await userEvent.click(button("Save the correction"));
    expect(await screen.findByText(/it is not recorded twice/)).toBeInTheDocument();
    await userEvent.click(button("Save the correction"));
    expect(await screen.findByText(/Already recorded at/)).toBeInTheDocument();
    const keys = mocked.mock.calls.filter(([p]) => p.endsWith("/correct")).map(([, i]) => (i!.json as { idempotency_key: string }).idempotency_key);
    expect(keys[0]).toBe(keys[1]);
  });

  it("after an unknown outcome a correction is frozen until the same request is answered", async () => {
    stored = done();
    let answers = 0;
    backend((path) => {
      if (!path.endsWith("/correct")) return undefined;
      if (answers++ === 0) throw new ApiError(0, "network_error", "x");
      return { receipt: done({ corrections: [correction], effective: { ...correction } }), differences: [], replayed_at: null };
    });
    renderAt("/goods-in/r1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Correct Milk" }));
    await typeIn("Pieces that really came, good ones", "10");
    await typeIn("Reason", "Two were missing");
    await userEvent.click(button("Save the correction"));
    await screen.findByText(/it is not recorded twice/);
    for (const label of ["Pieces that really came, good ones", "Reason", "Day", "Cost of one pack"]) expect(screen.getByLabelText(label)).toBeDisabled();
    await userEvent.click(button("Save the correction"));
    await screen.findByText("The correction is saved.");
    const sent = mocked.mock.calls.filter(([p]) => p.endsWith("/correct")).map(([, i]) => i!.json);
    expect(sent[1]).toEqual(sent[0]);
  });

  it("a correction to a quantity that can hardly be right is asked about", async () => {
    stored = done();
    renderAt("/goods-in/r1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Correct Milk" }));
    await typeIn("Pieces that really came, good ones", "216");
    await typeIn("Reason", "Mistyped");
    await userEvent.click(button("Save the correction"));
    expect(await screen.findByRole("dialog", { name: "Is 216 pieces right?" })).toBeInTheDocument();
    expect(mocked.mock.calls.filter(([p]) => p.endsWith("/correct"))).toEqual([]);
  });

  it("a scan on a page that takes none says so, and submits nothing", async () => {
    stored = done();
    renderAt("/goods-in/r1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Correct Milk" }));
    await typeIn("Pieces that really came, good ones", "10");
    await typeIn("Reason", "Two were missing");
    await pause(600);
    await burst("case");
    await pause(50);
    expect(mocked.mock.calls.filter(([p]) => p.endsWith("/correct"))).toEqual([]);
    expect(screen.getByLabelText("Reason")).toHaveValue("Two were missing");
    expect(screen.getByText(/A scan here is not taken/)).toBeInTheDocument();
  });

  it("a correction based on older values shows the newer ones, and goes on from them", async () => {
    stored = done({ expiry_date: "2027-01-05" });
    const now = done({ expiry_date: "2027-01-05", corrections: [correction], effective: { ...correction, quantity: 10, expiry_date: "2027-02-01" } });
    let answers = 0;
    backend((path) => {
      if (!path.endsWith("/correct")) return undefined;
      if (answers++ === 0) throw new ApiError(409, "line_corrected", "x", { line: now.lines[0] });
      return { receipt: now, differences: [], replayed_at: null };
    });
    renderAt("/goods-in/r1", routes, MANAGER);
    await userEvent.click(await screen.findByRole("button", { name: "Correct Milk" }));
    await typeIn("Pieces that really came, good ones", "8");
    await typeIn("Reason", "Counted again");
    await userEvent.click(button("Save the correction"));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/Mona corrected this line meanwhile/)).toBeInTheDocument();
    expect(within(dialog).getByRole("row", { name: /Quantity/ })).toHaveTextContent(/10 pieces.*8 pieces/);
    expect(within(dialog).queryByRole("row", { name: /Use by/ })).toBeNull(); // I had not touched it
    await userEvent.click(within(dialog).getByRole("button", { name: "Go on from the new values" }));
    expect(screen.getByLabelText("Pieces that really came, good ones")).toHaveValue("8");
    expect(screen.getByLabelText("Month")).toHaveValue("02"); // the colleague's date
    expect(screen.getByText(/Stock goes down by 2 pieces/)).toBeInTheDocument();
    await userEvent.click(button("Save the correction"));
    await screen.findByText("The correction is saved.");
    const bodies = mocked.mock.calls.filter(([p]) => p.endsWith("/correct")).map(([, i]) => i!.json as Record<string, unknown>);
    expect(bodies.map((b) => [b.base_sequence, b.quantity, "expiry_date" in b])).toEqual([[0, 8, false], [1, 8, false]]);
    expect(bodies[0].idempotency_key).not.toBe(bodies[1].idempotency_key);
  });

  it("lines that never got in are still shown, and say so", async () => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("case");
    await screen.findByLabelText("How many packs");
    backend((_, init) => {
      if (init.method === "PUT") {
        stored = done();
        throw new ApiError(409, "receipt_posted", "x");
      }
      return undefined;
    });
    await userEvent.click(button("Save line"));
    const left = await screen.findByRole("region", { name: "Not in this delivery" });
    expect(left).toHaveTextContent(/Milk.*24 pieces/);
    await userEvent.click(within(left).getByRole("button", { name: "I have noted it" }));
    expect(screen.queryByRole("region", { name: "Not in this delivery" })).toBeNull();
  });
});

describe("what else a finished or corrected delivery touches", () => {
  /** Product pages, supplier pages, what is known of packs, and the list of deliveries. */
  const KEYS = [["products", "detail", "p1"], ["suppliers", "products", "v1"], supplyKey("p7"), ["goods-in", "list"]];
  const known = ({ queryClient }: ReturnType<typeof renderAt>) => {
    for (const key of KEYS) queryClient.setQueryData(key, {});
    return () => KEYS.filter((key) => queryClient.getQueryState(key)!.isInvalidated);
  };

  it("finishing one: all of them are read again", async () => {
    stored = receipt({ lines: [receiptLine({ quantity: 24 })] });
    const posted = receipt({ status: "posted", number: "GR-000001", posted_at: "2026-12-25T10:00:00Z", lines: stored.lines });
    backend((path, init) => (path === "/api/goods-in/r1/post" && init.method === "POST" ? { receipt: (stored = posted), differences } : undefined));
    const old = known(renderAt("/goods-in/r1/differences", routes, CLERK));
    await waitFor(() => expect(button("Finish delivery")).toBeEnabled());
    await userEvent.click(button("Finish delivery"));
    await userEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Finish delivery" }));
    await screen.findByRole("heading", { name: /GR-000001/ });
    expect(old()).toEqual(KEYS);
  });

  it("correcting one: likewise", async () => {
    stored = receipt({ status: "posted", number: "GR-000001", posted_at: "2026-12-25T08:00:00Z", lines: [receiptLine()] });
    backend((path) => (path.endsWith("/correct") ? { receipt: stored, differences: [], replayed_at: null } : undefined));
    const old = known(renderAt("/goods-in/r1", routes, [...CLERK, "goods_in.correct", "costs.view"]));
    await userEvent.click(await screen.findByRole("button", { name: "Correct Milk" }));
    await typeIn("Pieces that really came, good ones", "10");
    await typeIn("Reason", "Two were missing");
    await userEvent.click(button("Save the correction"));
    await waitFor(() => expect(old()).toEqual(KEYS));
  });
});

describe("reads that nobody asked for", () => {
  it("say that they are a poll; the user's own reads and saves do not", async () => {
    vi.useRealTimers();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { queryClient } = renderAt("/goods-in/r1", routes, CLERK);
    await scan("milk");
    await typeIn("How many packs", "2");
    await userEvent.click(button("Save line"));
    await waitFor(() => expect(puts()).toHaveLength(1));
    const polls = () => mocked.mock.calls.map(([path, init]) => [path, new Headers(init?.headers).get("X-Background-Poll")] as const);
    expect(polls().filter(([, poll]) => poll !== null)).toEqual([]);
    mocked.mockClear();
    await act(() => vi.advanceTimersByTimeAsync(31_000));
    expect(polls()).toEqual([["/api/goods-in/r1", "1"]]);
    await act(() => queryClient.refetchQueries({ queryKey: ["goods-in", "detail"] })); // as after a save
    expect(polls().at(-1)).toEqual(["/api/goods-in/r1", null]);
  });
});
