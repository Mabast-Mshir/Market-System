import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { PendingLinesHost } from "../../app/PendingLinesHost";
import { initI18n } from "../../i18n";
import { forgetPendingLines } from "../../lib/pendingLines";
import { renderAt } from "../products/testUtils";
import { order, orderLine, rice } from "../purchasing/testData";
import { offer, supply } from "../suppliers/testData";
import { DifferencesPage } from "./DifferencesPage";
import { ReceivePage } from "./ReceivePage";
import { difference, receipt, receiptLine } from "./testData";
import type { Difference, Receipt, StockScan } from "./types";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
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

let stored: Receipt;
let differences: Difference[];
let online: boolean;
type Extra = (path: string, init: ApiInit) => unknown;
function backend(extra: Extra = () => undefined) {
  mocked.mockImplementation(async (path: string, init: ApiInit = {}) => {
    if (!online) throw new ApiError(0, "network_error", "x");
    const over = extra(path, init);
    if (over !== undefined) return over as never;
    const json = init.json as Record<string, unknown>;
    if (path === "/api/stock/scan") {
      const found = SCANS[json.code as string];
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
async function scan(code: string) {
  await userEvent.type(await scanBox(), `${code}{Enter}`);
}
const typeIn = async (label: string | RegExp, text: string) => {
  const field = await screen.findByLabelText(label);
  await userEvent.clear(field);
  await userEvent.type(field, text);
};
const received = () => screen.findByRole("region", { name: "Received so far" });
const row = async (name: string) => within(await received()).findByRole("row", { name: new RegExp(name) });

beforeAll(() => initI18n("en"));
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-25T10:00:00Z") });
  mocked.mockReset();
  sessionStorage.clear();
  stored = receipt();
  differences = [difference()];
  online = true;
  backend();
});
afterEach(() => {
  forgetPendingLines();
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
    await userEvent.keyboard("yog{Enter}");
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
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("999");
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
    await userEvent.keyboard("27{Enter}");
    await waitFor(() => expect(puts()).toMatchObject([{ body: { expiry_date: "2027-03-05" } }]));
  });

  it.each([["271226", "very close"], ["050530", "more than two years away"]])("%s: asks once whether the date is right", async (typed, said) => {
    renderAt("/goods-in/r1", routes, CLERK);
    await scan("yog");
    await typeIn(/^How many (packs|pieces)$/, "2");
    await userEvent.type(screen.getByLabelText("Day"), `${typed}{Enter}`);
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
    await userEvent.type(screen.getByLabelText("Day"), "241226{Enter}");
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
