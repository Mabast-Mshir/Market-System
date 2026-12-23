import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { FakeBasket } from "./sellTestUtils";
import { FakeServer, renderTill, SHIFT } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
let basket: FakeBasket;
beforeEach(() => {
  server = new FakeServer();
  server.attach(mocked);
  server.signedIn = true;
  server.shift = { ...SHIFT };
  basket = new FakeBasket();
  basket.attach(server);
});
afterEach(() => vi.useRealTimers());

const scanBox = () => screen.findByRole("textbox", { name: "Scan a barcode" });
async function scan(code: string) {
  const box = await scanBox();
  await userEvent.type(box, `${code}{Enter}`);
}
const lastRows = () => screen.getAllByRole("row").slice(1);
const calls = (method: string, path: string) => server.calls.filter((c) => c.method === method && c.path === path);
const idle = () => waitFor(() => expect(screen.getByRole("button", { name: /^Suspend/ })).toBeEnabled());
const key = (k: string) => fireEvent.keyDown(document.activeElement ?? document.body, { key: k });

describe("SellScreen", () => {
  it("burst of scans is sent in order", async () => {
    renderTill();
    const box = await scanBox();
    await userEvent.type(box, "111{Enter}333{Enter}111{Enter}333{Enter}111{Enter}", { delay: null });
    await waitFor(() => expect(basket.scanned).toHaveLength(5));
    expect(basket.scanned).toEqual(["111", "333", "111", "333", "111"]);
    expect(basket.maxInflight).toBe(1);
    await waitFor(() => expect(lastRows()).toHaveLength(5));
    expect(lastRows().map((r) => within(r).getAllByRole("cell")[0].textContent)).toEqual(["Milk", "Bread", "Milk", "Bread", "Milk"]);
  });

  it("unknown barcode opens prompt not error", async () => {
    renderTill();
    await scan("999");
    const dlg = await screen.findByRole("dialog", { name: "Unknown barcode" });
    expect(within(dlg).getByText("999")).toHaveAttribute("dir", "ltr");
    expect(within(dlg).getByRole("button", { name: "Search by name" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.click(within(dlg).getByRole("button", { name: "Call supervisor" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByRole("status", { name: "Notice" })).toHaveTextContent("Ask a supervisor");
  });

  it("pauses the queue behind a prompt, shows how many wait, resumes when it closes", async () => {
    renderTill();
    const box = await scanBox();
    await userEvent.type(box, "999{Enter}111{Enter}333{Enter}", { delay: null });
    const dlg = await screen.findByRole("dialog", { name: "Unknown barcode" });
    expect(basket.scanned).toEqual(["999"]);
    expect(await screen.findByText("2 scans waiting")).toBeInTheDocument();
    await userEvent.click(within(dlg).getByRole("button", { name: "Call supervisor" }));
    await waitFor(() => expect(basket.scanned).toEqual(["999", "111", "333"]));
    await waitFor(() => expect(lastRows()).toHaveLength(2));
    expect(screen.queryByText(/scans waiting/)).toBeNull();
  });

  it("adds from the name search through POST /current/lines, weighing weight products", async () => {
    renderTill();
    await scan("999");
    const dlg = await screen.findByRole("dialog", { name: "Unknown barcode" });
    await userEvent.click(within(dlg).getByRole("button", { name: "Search by name" }));
    const search = await screen.findByRole("dialog", { name: "Find a product" });
    await userEvent.type(within(search).getByRole("searchbox"), "appl");
    await userEvent.click(await within(search).findByRole("button", { name: /Apples/ }));
    const weigh = await screen.findByRole("dialog", { name: "Weigh the item" });
    await userEvent.type(within(weigh).getByLabelText("Weight (kg)"), "0.5{Enter}");
    await waitFor(() => expect(calls("POST", "/api/baskets/current/lines")).toHaveLength(1));
    expect(calls("POST", "/api/baskets/current/lines")[0].json).toEqual({ product_id: "p2", quantity: 500 });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByText("0.500 kg")).toBeInTheDocument();
  });

  it("weight dialog sends grams", async () => {
    renderTill();
    await scan("222");
    const weigh = await screen.findByRole("dialog", { name: "Weigh the item" });
    await userEvent.type(within(weigh).getByLabelText("Weight (kg)"), "1.25");
    await userEvent.click(within(weigh).getByRole("button", { name: "Add" }));
    await waitFor(() => expect(calls("POST", "/api/baskets/current/lines")).toHaveLength(1));
    expect(calls("POST", "/api/baskets/current/lines")[0].json).toEqual({ product_id: "p2", quantity: 1250 });
    expect(await screen.findByText("1.250 kg")).toBeInTheDocument();
    expect(within(screen.getByRole("table", { name: "Basket" })).getByText("$5.00")).toBeInTheDocument();
  });

  it("weight dialog refuses more than 3 decimals, zero and over 100 kg, sending nothing", async () => {
    renderTill();
    await scan("222");
    const weigh = await screen.findByRole("dialog", { name: "Weigh the item" });
    const field = within(weigh).getByLabelText("Weight (kg)");
    for (const bad of ["1.2345", "0", "100.001"]) {
      await userEvent.clear(field);
      await userEvent.type(field, `${bad}{Enter}`);
      expect(await within(weigh).findByText(/from 0.001 to 100 kg/)).toBeInTheDocument();
      expect(field).toHaveAttribute("aria-invalid", "true");
    }
    expect(calls("POST", "/api/baskets/current/lines")).toHaveLength(0);
  });

  it("shows each line's promotions and savings under it, and the basket's savings", async () => {
    basket.promotions = [
      { promotion_id: "pr1", name: { en: "Milk week" }, kind: "amount_off", saving_minor: 50, line_ids: ["l1"] },
      { promotion_id: "pr2", name: { ar: "عرض الخبز" }, kind: "percent_off", saving_minor: 15, line_ids: ["l2"] },
    ];
    renderTill();
    await scan("111");
    await scan("333");
    await screen.findByText("Bread");
    const [milk, bread] = within(screen.getByRole("table", { name: "Basket" })).getAllByRole("row").slice(1);
    expect(within(milk).getByText("Milk week")).toBeInTheDocument();
    expect(within(milk).getByText("-$0.50")).toHaveAttribute("dir", "ltr");
    expect(within(milk).queryByText("-$0.15")).toBeNull();
    expect(within(bread).getByText("عرض الخبز")).toBeInTheDocument(); // no English name: any will do
    expect(within(bread).getByText("-$0.15")).toBeInTheDocument();
    const totals = screen.getByRole("group", { name: "Total" });
    expect(totals).toHaveTextContent("Savings $0.65");
    expect(totals).toHaveTextContent("$3.35");
  });

  it("shows no savings line when nothing is saved", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    expect(screen.getByRole("group", { name: "Total" })).not.toHaveTextContent("Savings");
  });

  it("totals come from server response", async () => {
    basket.forcedTotal = 9999;
    renderTill();
    await scan("111");
    await scan("333");
    expect(await screen.findByText("$99.99")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Total" })).toHaveTextContent("$99.99");
    expect(screen.queryByText("$4.00")).toBeNull(); // 2.50 + 1.50: never summed on the client
  });

  it("shows the basket as an accessible table with the selected row, strike-through and a voided marker", async () => {
    renderTill();
    await scan("111");
    await scan("333");
    await screen.findByText("Bread");
    const table = screen.getByRole("table", { name: "Basket" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[1]).toHaveAttribute("aria-selected", "true");
    expect(rows[0]).toHaveAttribute("aria-selected", "false");
    key("ArrowUp");
    await waitFor(() => expect(rows[0]).toHaveAttribute("aria-selected", "true"));
    key("F4");
    const confirm = await screen.findByRole("dialog", { name: "Void line" });
    expect(confirm).toHaveTextContent("Milk");
    await userEvent.click(within(confirm).getByRole("button", { name: "Void line" }));
    await waitFor(() => expect(calls("POST", "/api/baskets/current/lines/l1/void")).toHaveLength(1));
    const voided = (await within(table).findByText("Milk")).closest("tr")!;
    expect(voided.className).toMatch(/voided/);
    expect(within(voided).getByText("Voided")).toBeInTheDocument();
    expect(within(voided).getAllByText("$2.50")[0].closest("[dir]")).toHaveAttribute("dir", "ltr");
    expect(voided).toHaveAttribute("aria-selected", "false");
    await waitFor(() => expect(within(table).getByText("Bread").closest("tr")).toHaveAttribute("aria-selected", "true"));
  });

  it("scan input regains focus after dialog closes", async () => {
    renderTill();
    const box = await scanBox();
    expect(box).toHaveFocus();
    key("F2");
    const dlg = await screen.findByRole("dialog", { name: "Find a product" });
    expect(box).not.toHaveFocus();
    await userEvent.click(within(dlg).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(box).toHaveFocus());
    // a click on some other control hands focus straight back
    await userEvent.click(screen.getByRole("button", { name: /Resume/ }));
    await userEvent.click(await screen.findByRole("button", { name: "Close" }));
    await waitFor(() => expect(box).toHaveFocus());
  });

  it("keyboard only: F2 opens search, Escape closes, F4 voids selected line", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    key("F2");
    expect(await screen.findByRole("dialog", { name: "Find a product" })).toBeInTheDocument();
    key("Escape");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    key("F4");
    const confirm = await screen.findByRole("dialog", { name: "Void line" });
    await userEvent.type(within(confirm).getByLabelText("Reason (optional)"), "wrong item{Enter}");
    await waitFor(() => expect(calls("POST", "/api/baskets/current/lines/l1/void")).toHaveLength(1));
    expect(calls("POST", "/api/baskets/current/lines/l1/void")[0].json).toEqual({ reason: "wrong item" });
  });

  it("holding F4 opens one confirm step and voids at most one line", async () => {
    renderTill();
    await scan("111");
    await scan("333");
    await screen.findByText("Bread");
    key("F4");
    await screen.findByRole("dialog", { name: "Void line" });
    for (let i = 0; i < 5; i++) fireEvent.keyDown(document.body, { key: "F4", repeat: true });
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    for (let i = 0; i < 5; i++) fireEvent.keyDown(document.body, { key: "F4", repeat: true }); // still held
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls("POST", "/api/baskets/current/lines/l2/void")).toHaveLength(1);
    expect(calls("POST", "/api/baskets/current/lines/l1/void")).toHaveLength(0);
  });

  it("F5 and the other function keys are prevented even with a dialog open; reload is guarded while scans are pending", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    key("F2");
    await screen.findByRole("dialog", { name: "Find a product" });
    for (const k of ["F5", "F11", "F12", "F1"]) {
      const ev = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true });
      act(() => void document.activeElement!.dispatchEvent(ev));
      expect(ev.defaultPrevented, k).toBe(true);
    }
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload); // a basket is open
    expect(unload.defaultPrevented).toBe(true);
  });

  it("an empty till does not guard reload", async () => {
    renderTill();
    await scanBox();
    const unload = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(unload);
    expect(unload.defaultPrevented).toBe(false);
  });

  it("an F6 override goes to the line picked, even if scans land while the dialog is open", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    basket.scanGate = () => gate;
    await scan("333"); // held open on the server
    key("F6");
    const dlg = await screen.findByRole("dialog", { name: "Override price" });
    expect(dlg).toHaveTextContent("Milk");
    expect(dlg).toHaveTextContent("$2.50");
    await userEvent.type(within(dlg).getByLabelText("New unit price"), "1.00");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "damaged");
    release(); // the scan lands: l2 becomes the newest line
    await waitFor(() => expect(basket.lines).toHaveLength(2));
    await userEvent.click(within(dlg).getByRole("button", { name: "Override" }));
    await waitFor(() => expect(calls("POST", "/api/baskets/current/lines/l1/override")).toHaveLength(1));
    expect(calls("POST", "/api/baskets/current/lines/l2/override")).toHaveLength(0);
  });

  it("an F3 quantity change goes to the line picked, even if scans land while the dialog is open", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    basket.scanGate = () => gate;
    await scan("333");
    key("F3");
    const dlg = await screen.findByRole("dialog", { name: "Change quantity" });
    expect(dlg).toHaveTextContent("Milk");
    release();
    await waitFor(() => expect(basket.lines).toHaveLength(2));
    const field = within(dlg).getByLabelText("Quantity");
    await userEvent.clear(field);
    await userEvent.type(field, "3{Enter}");
    await waitFor(() => expect(calls("PATCH", "/api/baskets/current/lines/l1")).toHaveLength(1));
    expect(calls("PATCH", "/api/baskets/current/lines/l2")).toHaveLength(0);
  });

  it("a line dialog closes with a message when its line is voided elsewhere", async () => {
    const { queryClient } = renderTill();
    await scan("111");
    await screen.findByText("Milk");
    key("F3");
    await screen.findByRole("dialog", { name: "Change quantity" });
    basket.lines[0].voided_at = "2026-12-21T09:00:00Z";
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ["basket", "current"] }); });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("status", { name: "Notice" })).toHaveTextContent("changed or voided");
  });

  it("suspend, resume and void basket are refused while scans are pending", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    basket.scanGate = () => gate;
    await scan("333");
    key("F7");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByRole("status", { name: "Notice" })).toHaveTextContent("still being processed");
    key("F8");
    expect(screen.queryByRole("dialog")).toBeNull();
    for (const name of [/^Suspend/, /^Resume/, "Void basket"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    release();
    await waitFor(() => expect(screen.getByRole("button", { name: /^Suspend/ })).toBeEnabled());
    key("F7");
    expect(await screen.findByRole("dialog", { name: "Suspend basket" })).toBeInTheDocument();
  });

  it("function keys call preventDefault; F1, F5, F9, F11 and F12 open their screens; keys are inert behind a dialog", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    for (const k of ["F1", "F2", "F3", "F5", "F9", "F11", "F12"]) {
      const ev = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true });
      act(() => void document.activeElement!.dispatchEvent(ev));
      expect(ev.defaultPrevented, k).toBe(true);
      await screen.findByRole("dialog");
      key("Escape");
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    }
    key("F2");
    await screen.findByRole("dialog", { name: "Find a product" });
    key("F4"); // a dialog is open: no void
    key("F7");
    for (const k of ["F9", "F11", "F12"]) {
      const ev = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true });
      act(() => void document.activeElement!.dispatchEvent(ev));
      expect(ev.defaultPrevented, k).toBe(true); // swallowed, but nothing opens on top
    }
    expect(calls("POST", "/api/baskets/current/lines/l1/void")).toHaveLength(0);
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  it("F3 raises the quantity; a smaller one shows the void guidance and sends nothing", async () => {
    renderTill();
    await scan("111");
    await scan("333");
    await screen.findByText("Bread");
    key("F3");
    const dlg = await screen.findByRole("dialog", { name: "Change quantity" });
    const field = within(dlg).getByLabelText("Quantity");
    expect(field).toHaveValue("1");
    await userEvent.clear(field);
    await userEvent.type(field, "0{Enter}");
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("void the line");
    await userEvent.clear(field);
    await userEvent.type(field, "4{Enter}");
    await waitFor(() => expect(calls("PATCH", "/api/baskets/current/lines/l2")).toHaveLength(1));
    expect(calls("PATCH", "/api/baskets/current/lines/l2")[0].json).toEqual({ quantity: 4 });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByText("$6.00")).toBeInTheDocument();
  });

  it("a server void_required (the line grew elsewhere) shows the same guidance", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    key("F3");
    const dlg = await screen.findByRole("dialog", { name: "Change quantity" });
    basket.lines[0].quantity = 9; // another till raised it meanwhile
    const field = within(dlg).getByLabelText("Quantity");
    await userEvent.clear(field);
    await userEvent.type(field, "5{Enter}");
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("void the line");
    expect(calls("PATCH", "/api/baskets/current/lines/l1")).toHaveLength(1);
  });

  it("override needing approval retries with supervisor", async () => {
    basket.needApproval.add("override");
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    key("F6");
    const dlg = await screen.findByRole("dialog", { name: "Override price" });
    await userEvent.type(within(dlg).getByLabelText("New unit price"), "1.00");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "damaged box");
    await userEvent.click(within(dlg).getByRole("button", { name: "Override" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    expect(calls("POST", "/api/baskets/current/lines/l1/override")).toHaveLength(1);
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "boss");
    await userEvent.type(within(approval).getByLabelText("PIN"), "4321");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(calls("POST", "/api/baskets/current/lines/l1/override")).toHaveLength(2));
    expect(calls("POST", "/api/baskets/current/lines/l1/override")[1].json).toEqual({
      unit_price_minor: 100, reason: "damaged box", approval: { username: "boss", pin: "4321" },
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect((await screen.findAllByText("$1.00")).length).toBeGreaterThan(0);
  });

  it("override shows translated messages for label_priced and override_over_limit", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    key("F6");
    const dlg = await screen.findByRole("dialog", { name: "Override price" });
    await userEvent.type(within(dlg).getByLabelText("New unit price"), "abc");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "x");
    expect(within(dlg).getByRole("button", { name: "Override" })).toBeDisabled();
    await userEvent.clear(within(dlg).getByLabelText("New unit price"));
    await userEvent.type(within(dlg).getByLabelText("New unit price"), "0.10");
    basket.failNext = null;
    server.hook = async (c) => {
      if (c.path.endsWith("/override")) throw new ApiError(422, "override_over_limit", "x");
      return basket.handle(c);
    };
    await userEvent.click(within(dlg).getByRole("button", { name: "Override" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("larger than the allowed limit");
  });

  it("void basket asks for a reason, uses approval and empties the screen", async () => {
    basket.needApproval.add("void");
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    await userEvent.click(screen.getByRole("button", { name: "Void basket" }));
    const dlg = await screen.findByRole("dialog", { name: "Void basket" });
    expect(within(dlg).getByRole("button", { name: "Void basket" })).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Reason"), "customer left");
    await userEvent.click(within(dlg).getByRole("button", { name: "Void basket" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "boss");
    await userEvent.type(within(approval).getByLabelText("PIN"), "4321");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls("POST", "/api/baskets/current/void")[1].json).toEqual({
      reason: "customer left", approval: { username: "boss", pin: "4321" },
    });
    await waitFor(() => expect(screen.queryByText("Milk")).toBeNull());
    expect(screen.getByText("Nothing scanned yet")).toBeInTheDocument();
  });

  it("suspend asks for confirmation, then clears the screen; resume lists it in store time", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    await idle();
    key("F7");
    const confirm = await screen.findByRole("dialog", { name: "Suspend basket" });
    await userEvent.click(within(confirm).getByRole("button", { name: "Suspend" }));
    await waitFor(() => expect(screen.queryByText("Milk")).toBeNull());
    expect(calls("POST", "/api/baskets/current/suspend")).toHaveLength(1);
    key("F8");
    const list = await screen.findByRole("dialog", { name: "Suspended baskets" });
    const row = await within(list).findByRole("row", { name: /\$2\.50/ });
    expect(row).toHaveTextContent("1 item");
    expect(row).toHaveTextContent(/9:30/); // suspended 2026-12-21T09:30Z, store timezone UTC
    expect(row).toHaveTextContent(/9:00|21:00/); // expires
    await userEvent.click(within(row).getByRole("button", { name: "Resume" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByText("Milk")).toBeInTheDocument();
  });

  it("resume taken basket shows translated message", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    await idle();
    key("F7");
    await userEvent.click(within(await screen.findByRole("dialog", { name: "Suspend basket" })).getByRole("button", { name: "Suspend" }));
    await waitFor(() => expect(screen.queryByText("Milk")).toBeNull());
    basket.resumeError = new ApiError(409, "basket_taken", "x");
    key("F8");
    const list = await screen.findByRole("dialog", { name: "Suspended baskets" });
    const before = calls("GET", "/api/baskets/suspended").length;
    await userEvent.click(await within(list).findByRole("button", { name: "Resume" }));
    expect(await within(list).findByRole("alert")).toHaveTextContent("no longer suspended");
    await waitFor(() => expect(calls("GET", "/api/baskets/suspended").length).toBeGreaterThan(before));
  });

  it("resume with a basket already open tells the cashier to suspend or finish it first", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    await idle();
    key("F7");
    await userEvent.click(within(await screen.findByRole("dialog", { name: "Suspend basket" })).getByRole("button", { name: "Suspend" }));
    await waitFor(() => expect(screen.queryByText("Milk")).toBeNull());
    basket.resumeError = new ApiError(409, "basket_open", "x");
    key("F8");
    const list = await screen.findByRole("dialog", { name: "Suspended baskets" });
    await userEvent.click(await within(list).findByRole("button", { name: "Resume" }));
    expect(await within(list).findByRole("alert")).toHaveTextContent("Suspend or finish it first");
  });

  it("a network error on a scan is not re-sent: the basket is refetched and the cashier told which barcode", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    basket.failNext = new ApiError(0, "network_error", "x");
    const before = calls("GET", "/api/baskets/current").length;
    await scan("333");
    const alert = await screen.findByRole("alert", { name: "Scans to check" });
    expect(alert).toHaveTextContent("Check barcode •••• 333 — scan it again only if it is missing.");
    await waitFor(() => expect(calls("GET", "/api/baskets/current").length).toBeGreaterThan(before));
    expect(basket.scanned).toEqual(["111"]);
  });

  it("the check notice lists every unsure barcode, survives later scans and goes only when dismissed", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    basket.failNext = new ApiError(503, "http_503", "x");
    await scan("333");
    await screen.findByRole("alert", { name: "Scans to check" });
    basket.failNext = new ApiError(200, "invalid_response", "x");
    await new Promise((r) => setTimeout(r, 60));
    await scan("555");
    await waitFor(() => expect(screen.getByRole("alert", { name: "Scans to check" })).toHaveTextContent("•••• 555"));
    await scan("111");
    await waitFor(() => expect(screen.getAllByText("Milk")).toHaveLength(2));
    const alert = screen.getByRole("alert", { name: "Scans to check" });
    expect(within(alert).getAllByRole("listitem").map((li) => li.textContent)).toEqual([
      "Check barcode •••• 333 — scan it again only if it is missing.",
      "Check barcode •••• 555 — scan it again only if it is missing.",
    ]);
    await userEvent.click(within(alert).getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("alert", { name: "Scans to check" })).toBeNull();
  });

  it("an unsure scan is shown masked: it may have been a card's code", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    basket.failNext = new ApiError(0, "network_error", "x");
    await scan("GIFTCARD0001");
    const alert = await screen.findByRole("alert", { name: "Scans to check" });
    expect(alert).toHaveTextContent("Check barcode •••• 0001");
    expect(document.body.textContent).not.toContain("GIFTCARD0001");
  });

  it("the weigh prompt after a scan shows the scanned code", async () => {
    renderTill();
    await scan("222");
    const weigh = await screen.findByRole("dialog", { name: "Weigh the item" });
    expect(within(weigh).getByText("222")).toHaveAttribute("dir", "ltr");
  });

  it("a scan that gets a 401 is re-sent after unlock", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    basket.failNext = new ApiError(401, "not_authenticated", "x");
    await scan("333");
    const lock = await screen.findByRole("dialog", { name: "Locked" });
    expect(basket.scanned).toEqual(["111"]);
    await userEvent.type(within(lock).getByLabelText("PIN"), "1234");
    await userEvent.click(within(lock).getByRole("button", { name: "Unlock" }));
    await waitFor(() => expect(basket.scanned).toEqual(["111", "333"]));
    expect(await screen.findByText("Bread")).toBeInTheDocument();
  });

  it("any other scan error opens a message prompt and no_price asks for a supervisor", async () => {
    renderTill();
    await scan("111");
    await screen.findByText("Milk");
    basket.failNext = new ApiError(409, "no_price", "x");
    await scan("333");
    const dlg = await screen.findByRole("dialog", { name: "Cannot sell this item" });
    expect(dlg).toHaveTextContent("no price");
    await userEvent.click(within(dlg).getByRole("button", { name: "OK" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});
