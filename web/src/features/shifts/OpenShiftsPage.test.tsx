import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route } from "react-router-dom";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { OpenShiftsPage } from "./OpenShiftsPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const SHIFT = {
  id: "sh1", till_id: "t1", till_code: "T1", user_id: "u9", cashier: "Sara",
  business_day: "2026-12-20", opened_at: "2026-12-20T05:00:00Z",
};
type Call = [string, (RequestInit & { json?: unknown }) | undefined];
const posts = () => (mocked.mock.calls as Call[]).filter(([, i]) => i?.method === "POST");
let open: (typeof SHIFT)[];
let closeError: ApiError | null;

beforeEach(() => {
  mocked.mockReset();
  open = [SHIFT];
  closeError = null;
  mocked.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/api/shifts/open") return open;
    if (path === "/api/shifts/sh1/force-close" && init?.method === "POST") {
      if (closeError) throw closeError;
      open = [];
      return { ...SHIFT, closed_at: "2026-12-20T20:00:00Z", expected_minor: 10500, counted_minor: 10400, variance_minor: -100 };
    }
    throw new Error(`unexpected ${path}`);
  });
});

const routes = <Route path="/shifts" element={<OpenShiftsPage />} />;

describe("OpenShiftsPage", () => {
  it("lists open shifts without any expected cash (a blind count)", async () => {
    renderAt("/shifts", routes, ["shifts.force_close"]);
    const row = (await screen.findByText("T1")).closest("tr")!;
    expect(within(row).getByText("T1")).toHaveAttribute("dir", "ltr");
    expect(within(row).getByText("Sara")).toHaveAttribute("dir", "auto");
    expect(screen.queryByText("Expected")).toBeNull(); // no expected figure before the close
  });

  it("force-closes with a counted amount and a reason, then shows the variance", async () => {
    renderAt("/shifts", routes, ["shifts.force_close"]);
    await userEvent.click(await screen.findByRole("button", { name: "Force close T1 (Sara)" }));
    const dlg = screen.getByRole("dialog", { name: "Force close a shift" });
    expect(within(dlg).queryByText("Expected")).toBeNull();
    const submit = within(dlg).getByRole("button", { name: "Force close" });
    expect(submit).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Counted cash"), "104.00");
    expect(submit).toBeDisabled(); // a reason is required too
    await userEvent.type(within(dlg).getByLabelText("Reason"), "  cashier went home ");
    await userEvent.click(submit);
    await waitFor(() => expect(posts()).toHaveLength(1));
    expect(posts()[0][1]!.json).toEqual({ counted_minor: 10400, reason: "cashier went home" });
    const result = await screen.findByRole("status");
    expect(result).toHaveTextContent("$105.00");
    expect(result).toHaveTextContent("$104.00");
    expect(result).toHaveTextContent("-$1.00");
    expect(await screen.findByText("No shift is open.")).toBeInTheDocument();
  });

  it("shows the translated refusal when the till has a basket in progress", async () => {
    closeError = new ApiError(409, "shift_has_basket", "x");
    renderAt("/shifts", routes, ["shifts.force_close"]);
    await userEvent.click(await screen.findByRole("button", { name: "Force close T1 (Sara)" }));
    const dlg = screen.getByRole("dialog", { name: "Force close a shift" });
    await userEvent.type(within(dlg).getByLabelText("Counted cash"), "1");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "x");
    await userEvent.click(within(dlg).getByRole("button", { name: "Force close" }));
    expect(await within(dlg).findByRole("alert")).toHaveTextContent("basket suspended in this shift");
  });

  it("refuses a card number in the reason before sending", async () => {
    renderAt("/shifts", routes, ["shifts.force_close"]);
    await userEvent.click(await screen.findByRole("button", { name: "Force close T1 (Sara)" }));
    const dlg = screen.getByRole("dialog", { name: "Force close a shift" });
    await userEvent.type(within(dlg).getByLabelText("Counted cash"), "1");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "4111 1111 1111 1111");
    expect(within(dlg).getByRole("button", { name: "Force close" })).toBeDisabled();
    expect(within(dlg).getByRole("alert")).toHaveTextContent("card number");
  });
});
