import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { STORE, product, renderAt } from "../products/testUtils";
import { ManualSalePage } from "./ManualSalePage";
import { clearSessionKeys } from "../../app/clearKeys";
import { clearManualSales } from "./manualSaleKey";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { ApiError as RealApiError, apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const settings = {
  tax_rounding: "half_up", cash_rounding_minor: 0, denominations: [], refund_limit_minor: null,
  price_override_max_bp: 0, blind_close: false, till_idle_lock_minutes: 5, receipt_header: {}, scale_layouts: [],
  tenders: [
    { code: "cash", kind: "cash", label: { en: "Cash" }, requires_reference: false },
    { code: "card", kind: "recorded", label: { en: "Card" }, requires_reference: true },
  ],
};
type Call = [string, (RequestInit & { json?: any }) | undefined];
const posts = () => (mocked.mock.calls as Call[]).filter(([p, i]) => p === "/api/sales/manual" && i?.method === "POST");
let postImpl: () => Promise<unknown>;

beforeEach(() => {
  mocked.mockReset();
  clearManualSales();
  postImpl = async () => ({ receipt_code: "M-000007" });
  mocked.mockImplementation(async (path: string) => {
    if (path === "/api/settings/checkout") return settings;
    if (path.startsWith("/api/products")) return { items: [product()], next_cursor: null };
    if (path === "/api/sales/manual") return postImpl();
    throw new Error(`unexpected ${path}`);
  });
});

const routes = <Route path="/sales/manual" element={<ManualSalePage />} />;
const baghdad = { me: { id: "u1", username: "m", display_name: "M", role: "manager", permissions: ["sales.manual_entry"],
  store: { ...STORE, timezone: "Asia/Baghdad" } } };

async function fill(note = "Power cut slip 12") {
  const view = renderAt("/sales/manual", routes, ["sales.manual_entry"], baghdad);
  fireWhen();
  await userEvent.click(screen.getByRole("button", { name: "Add line" }));
  await userEvent.type(await screen.findByLabelText("Name, SKU or barcode"), "milk");
  await userEvent.click(await screen.findByRole("button", { name: /Milk/ }));
  await screen.findByLabelText("Quantity");
  await userEvent.type(await screen.findByLabelText("Amount"), "12.50");
  await userEvent.type(screen.getByLabelText("Note"), note);
  return view;
}
function fireWhen() {
  const input = screen.getByLabelText(/Date and time of the sale/) as HTMLInputElement;
  // userEvent cannot type into datetime-local reliably in jsdom: set the value directly.
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  setter.call(input, "2026-12-20T09:30");
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("ManualSalePage", () => {
  it("manual sale sends occurred_at with store offset", async () => {
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await waitFor(() => expect(posts()).toHaveLength(1));
    const body = posts()[0][1]!.json;
    expect(body.occurred_at).toBe("2026-12-20T09:30:00+03:00");
    expect(body.lines).toEqual([{ product_id: "p1", quantity: 1, unit_price_minor: 1250 }]);
    expect(body.tenders).toEqual([{ method: "cash", amount_minor: 1250 }]);
    expect(body.note).toBe("Power cut slip 12");
    expect(await screen.findByTestId("manual-code")).toHaveTextContent("M-000007");
  });

  it("does not offer points, gift cards or store credit (the server refuses them)", async () => {
    mocked.mockImplementation(async (path: string) => {
      if (path === "/api/settings/checkout") {
        return { ...settings, tenders: [...settings.tenders, { code: "points", kind: "points", label: { en: "Points" }, requires_reference: false }, { code: "gift_card", kind: "gift_card", label: { en: "Gift card" }, requires_reference: false }, { code: "store_credit", kind: "store_credit", label: { en: "Store credit" }, requires_reference: false }] };
      }
      throw new Error(`unexpected ${path}`);
    });
    renderAt("/sales/manual", routes, ["sales.manual_entry"], baghdad);
    await screen.findByRole("option", { name: "Card" });
    for (const name of ["Points", "Gift card", "Store credit"]) expect(screen.queryByRole("option", { name })).toBeNull();
  });

  it("manual sale reuses key on retry", async () => {
    let n = 0;
    postImpl = async () => {
      if (++n === 1) throw new RealApiError(0, "network_error", "no answer");
      return { receipt_code: "M-000008" };
    };
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await screen.findByText(/may already be recorded/);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByTestId("manual-code");
    expect(posts()[1][1]!.json.idempotency_key).toBe(posts()[0][1]!.json.idempotency_key);
  });

  it("an unknown outcome locks the form; Retry resends the identical key and body", async () => {
    let n = 0;
    postImpl = async () => {
      if (++n === 1) throw new RealApiError(503, "unavailable", "down");
      return { receipt_code: "M-000009" };
    };
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await screen.findByText(/may already be recorded/);
    expect(screen.getByLabelText("Note")).toBeDisabled();
    expect(screen.getByLabelText("Amount")).toBeDisabled();
    expect(screen.getByLabelText("Quantity")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Record sale" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByTestId("manual-code");
    expect(posts()).toHaveLength(2);
    expect(posts()[1][1]!.json).toEqual(posts()[0][1]!.json);
  });

  it("after a remount during the unknown phase the same key and body go out", async () => {
    let n = 0;
    postImpl = async () => {
      if (++n === 1) throw new RealApiError(0, "network_error", "no answer");
      return { receipt_code: "M-000010" };
    };
    const first = await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await screen.findByText(/may already be recorded/);
    first.unmount();
    renderAt("/sales/manual", routes, ["sales.manual_entry"], baghdad);
    expect(await screen.findByLabelText("Note")).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByTestId("manual-code");
    expect(posts()[1][1]!.json).toEqual(posts()[0][1]!.json);
  });

  const failing = (...errors: RealApiError[]) => {
    postImpl = async () => {
      const e = errors.shift();
      if (e) throw e;
      return { receipt_code: "M-000012" };
    };
  };
  const bodies = () => posts().map(([, i]) => i!.json);

  it.each([401, 403])("a retry refused with %s after no answer still offers only the same sale", async (status) => {
    failing(new RealApiError(0, "network_error", "x"), new RealApiError(status, "forbidden", "x"));
    const first = await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(posts()).toHaveLength(2));
    expect(await screen.findByRole("button", { name: "Retry" })).toBeEnabled();
    expect(screen.getByLabelText("Note")).toBeDisabled();
    first.unmount(); // signed out and in again
    clearSessionKeys();
    renderAt("/sales/manual", routes, ["sales.manual_entry"], baghdad);
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await screen.findByTestId("manual-code");
    expect(bodies()[1]).toEqual(bodies()[0]);
    expect(bodies()[2]).toEqual(bodies()[0]);
  });

  it("another refusal after no answer opens the form; the same sale keeps its key, a changed one does not", async () => {
    failing(new RealApiError(0, "network_error", "x"), new RealApiError(409, "no_tax_rate", "x"), new RealApiError(409, "no_tax_rate", "x"));
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await userEvent.click(await screen.findByRole("button", { name: "Record sale" }));
    await waitFor(() => expect(posts()).toHaveLength(3));
    await userEvent.type(await screen.findByLabelText("Note"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await screen.findByTestId("manual-code");
    const [a, b, c, changed] = bodies().map((body) => body.idempotency_key);
    expect([b, c]).toEqual([a, a]);
    expect(changed).not.toBe(a);
  });

  it("signing out while it is being sent leaves the sale to retry", async () => {
    postImpl = () => new Promise(() => {});
    const first = await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await waitFor(() => expect(posts()).toHaveLength(1));
    first.unmount();
    clearSessionKeys();
    failing();
    renderAt("/sales/manual", routes, ["sales.manual_entry"], baghdad);
    await userEvent.click(await screen.findByRole("button", { name: "Retry" }));
    await screen.findByTestId("manual-code");
    expect(bodies()[1]).toEqual(bodies()[0]);
  });

  it("a definite error drops the key and unlocks the form", async () => {
    let n = 0;
    postImpl = async () => {
      if (++n === 1) throw new RealApiError(422, "note_invalid", "bad");
      return { receipt_code: "M-000011" };
    };
    await fill();
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await screen.findByRole("alert");
    expect(screen.getByLabelText("Note")).toBeEnabled();
    await userEvent.type(screen.getByLabelText("Note"), "x");
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    await screen.findByTestId("manual-code");
    expect(posts()[1][1]!.json.idempotency_key).not.toBe(posts()[0][1]!.json.idempotency_key);
  });

  it("blocks a note holding a card number before sending", async () => {
    await fill("paid with 4111 1111 1111 1111 ok");
    expect(screen.getByRole("alert")).toHaveTextContent(/card number/i);
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    expect(posts()).toHaveLength(0);
  });

  it("requires a note and a line", async () => {
    renderAt("/sales/manual", routes, ["sales.manual_entry"], baghdad);
    await userEvent.click(screen.getByRole("button", { name: "Record sale" }));
    expect(await screen.findByText("A note is required.")).toBeInTheDocument();
    expect(posts()).toHaveLength(0);
  });
});
