import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { cashMovementKeys } from "./drawerKeys";
import { FakeServer, renderTill, SHIFT } from "./testUtils";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
beforeEach(() => {
  cashMovementKeys.clear();
  server = new FakeServer();
  server.attach(mocked);
  server.signedIn = true;
});

const count = (name: string | RegExp) => screen.getByLabelText(name);

describe("ShiftOpen", () => {
  it("open float by denominations totals correctly (exponent 2)", async () => {
    server.denominations = [2000, 500, 25];
    renderTill();
    await userEvent.type(await screen.findByLabelText("Count of 20.00"), "3");
    await userEvent.type(count("Count of 5.00"), "1");
    await userEvent.type(count("Count of 0.25"), "7");
    // 3*2000 + 1*500 + 7*25 = 6675 minor units
    expect(screen.getByTestId("count-total")).toHaveTextContent("$66.75");
    await userEvent.click(screen.getByRole("button", { name: "Open shift" }));
    await waitFor(() => expect(server.posts("/api/shifts/open")).toHaveLength(1));
    expect(server.posts("/api/shifts/open")[0].json).toEqual({ counts: { "2000": 3, "500": 1, "25": 7 } });
  });

  it("open float by denominations totals correctly (exponent 0)", async () => {
    server.exponent = 0;
    server.denominations = [1000, 250, 50];
    renderTill();
    await userEvent.type(await screen.findByLabelText("Count of 1000"), "2");
    await userEvent.type(count("Count of 250"), "3");
    await userEvent.type(count("Count of 50"), "1");
    expect(screen.getByTestId("count-total")).toHaveTextContent("$2,800");
    await userEvent.click(screen.getByRole("button", { name: "Open shift" }));
    await waitFor(() => expect(server.posts("/api/shifts/open")).toHaveLength(1));
    expect(server.posts("/api/shifts/open")[0].json).toEqual({ counts: { "1000": 2, "250": 3, "50": 1 } });
  });

  it("does not lose precision on large counts (integer arithmetic)", async () => {
    server.denominations = [1, 5];
    renderTill();
    await userEvent.type(await screen.findByLabelText("Count of 0.01"), "999999");
    await userEvent.type(count("Count of 0.05"), "999999");
    expect(screen.getByTestId("count-total")).toHaveTextContent("$59,999.94");
  });

  it("rejects a non-integer or negative count", async () => {
    renderTill();
    const field = await screen.findByLabelText("Count of 1.00");
    await userEvent.type(field, "2.5-1");
    expect(field).toHaveValue("251");
  });

  it("single amount, exponent 2: 100.50 sends 10050", async () => {
    server.denominations = [];
    renderTill();
    await userEvent.type(await screen.findByLabelText("Opening float"), "100.50");
    await userEvent.click(screen.getByRole("button", { name: "Open shift" }));
    await waitFor(() => expect(server.posts("/api/shifts/open")).toHaveLength(1));
    expect(server.posts("/api/shifts/open")[0].json).toEqual({ opening_float_minor: 10050 });
  });

  it("single amount, exponent 0: 1500 sends 1500 and decimals are refused", async () => {
    server.denominations = [];
    server.exponent = 0;
    renderTill();
    const field = await screen.findByLabelText("Opening float");
    await userEvent.type(field, "15.5");
    await userEvent.click(screen.getByRole("button", { name: "Open shift" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter an amount");
    expect(server.posts("/api/shifts/open")).toHaveLength(0);
    await userEvent.clear(field);
    await userEvent.type(field, "1500");
    await userEvent.click(screen.getByRole("button", { name: "Open shift" }));
    await waitFor(() => expect(server.posts("/api/shifts/open")).toHaveLength(1));
    expect(server.posts("/api/shifts/open")[0].json).toEqual({ opening_float_minor: 1500 });
  });

  it("shows a translated server error", async () => {
    server.hook = (c) => {
      if (c.path === "/api/shifts/open") throw new ApiError(409, "shift_open", "x");
      return undefined;
    };
    renderTill();
    await userEvent.type(await screen.findByLabelText("Count of 1.00"), "1");
    await userEvent.click(screen.getByRole("button", { name: "Open shift" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A shift is already open");
  });
});

describe("ShiftClose", () => {
  beforeEach(() => {
    server.shift = { ...SHIFT };
  });
  const startClose = async () => {
    const view = renderTill();
    await userEvent.click(await screen.findByRole("button", { name: "Close shift" }));
    await screen.findByLabelText("Count of 1.00");
    return view;
  };

  it("close count does not show expected before submit", async () => {
    // a supervisor's /current is sent the figures even under blind close; they must never be cached or shown
    server.shift = { ...SHIFT, expected_minor: 12345, counted_minor: 12000, variance_minor: -345 };
    const { queryClient } = await startClose();
    await userEvent.type(screen.getByLabelText("Count of 1.00"), "120");
    expect(server.calls.some((c) => c.path === "/api/shifts/current")).toBe(true); // the shift WAS fetched
    const cached = JSON.stringify(queryClient.getQueryCache().getAll().map((q) => q.state.data));
    expect(cached).not.toContain("12345");
    expect(cached).not.toContain("expected_minor");
    expect(cached).not.toContain("variance_minor");
    expect(document.body.textContent).not.toMatch(/123\.45|12345|Expected/i);
    expect(server.posts("/api/shifts/current/close")).toHaveLength(0);
  });

  it("sends the counts, then shows expected, counted and variance and a printable slip", async () => {
    server.denominations = [100, 25];
    await startClose();
    await userEvent.type(screen.getByLabelText("Count of 1.00"), "120");
    await userEvent.click(screen.getByRole("button", { name: "Close shift" }));
    await waitFor(() => expect(server.posts("/api/shifts/current/close")).toHaveLength(1));
    expect(server.posts("/api/shifts/current/close")[0].json).toEqual({ counts: { "100": 120, "25": 0 } });
    const result = await screen.findByRole("region", { name: "Shift result" });
    expect(within(result).getByText("Expected")).toBeInTheDocument();
    expect(result).toHaveTextContent("$123.45");
    expect(result).toHaveTextContent("$120.00");
    expect(result).toHaveTextContent("-$3.45");
    const slip = document.querySelector(".till-slip") as HTMLElement;
    expect(slip).not.toBeNull();
    for (const text of ["T01", "Mona", "Opening float", "$100.00", "Expected", "Counted", "Variance"]) {
      expect(slip).toHaveTextContent(text);
    }
    let classes = "";
    const print = vi.spyOn(window, "print").mockImplementation(() => { classes = document.body.className; });
    await userEvent.click(within(result).getByRole("button", { name: "Print slip" }));
    expect(print).toHaveBeenCalled();
    expect(classes).toContain("printing-shift-slip"); // the slip print rules are scoped to this class
    window.dispatchEvent(new Event("afterprint"));
    expect(document.body.className).not.toContain("printing-shift-slip");
    print.mockRestore();
  });

  it("with no denominations configured closes by a single counted amount (exponent 2)", async () => {
    server.denominations = [];
    renderTill();
    await userEvent.click(await screen.findByRole("button", { name: "Close shift" }));
    await userEvent.type(await screen.findByLabelText("Counted total"), "120.5");
    expect(document.body.textContent).not.toMatch(/Expected/i);
    await userEvent.click(screen.getByRole("button", { name: "Close shift" }));
    await waitFor(() => expect(server.posts("/api/shifts/current/close")).toHaveLength(1));
    expect(server.posts("/api/shifts/current/close")[0].json).toEqual({ counted_minor: 12050 });
    expect(await screen.findByRole("region", { name: "Shift result" })).toHaveTextContent("$123.45");
  });

  it("single counted amount, exponent 0, refuses decimals", async () => {
    server.denominations = [];
    server.exponent = 0;
    renderTill();
    await userEvent.click(await screen.findByRole("button", { name: "Close shift" }));
    await userEvent.type(await screen.findByLabelText("Counted total"), "99.5");
    await userEvent.click(screen.getByRole("button", { name: "Close shift" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter an amount");
    expect(server.posts("/api/shifts/current/close")).toHaveLength(0);
  });

  it("shows a translated error when the till has an open basket", async () => {
    server.hook = (c) => {
      if (c.path === "/api/shifts/current/close") throw new ApiError(409, "basket_open", "x");
      return undefined;
    };
    await startClose();
    await userEvent.type(screen.getByLabelText("Count of 1.00"), "1");
    await userEvent.click(screen.getByRole("button", { name: "Close shift" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/basket/i);
  });
});

describe("CashMovementDialog", () => {
  beforeEach(() => {
    server.shift = { ...SHIFT };
  });
  async function openDialog() {
    renderTill();
    await userEvent.click(await screen.findByRole("button", { name: "Cash movement" }));
    return screen.getByRole("dialog", { name: "Cash movement" });
  }

  it("needs an amount and a reason, then posts the movement", async () => {
    const d = await openDialog();
    const record = within(d).getByRole("button", { name: "Record" });
    expect(record).toBeDisabled();
    await userEvent.click(within(d).getByRole("radio", { name: "Paid out" }));
    await userEvent.type(within(d).getByLabelText("Amount"), "12.50");
    expect(record).toBeDisabled();
    await userEvent.type(within(d).getByLabelText("Reason"), "  Milk delivery ");
    await userEvent.click(record);
    await waitFor(() => expect(server.posts("/api/shifts/current/cash-movements")).toHaveLength(1));
    expect(server.posts("/api/shifts/current/cash-movements")[0].json).toEqual({
      kind: "paid_out", amount_minor: 1250, reason: "Milk delivery", approval: undefined,
      idempotency_key: expect.any(String),
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("F10 opens it", async () => {
    renderTill();
    await screen.findByRole("button", { name: "Cash movement" });
    await userEvent.keyboard("{F10}");
    expect(await screen.findByRole("dialog", { name: "Cash movement" })).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("asks a supervisor when the server requires approval, and retries once with it", async () => {
    server.hook = (c) => {
      if (c.path === "/api/shifts/current/cash-movements" && !(c.json as { approval?: unknown }).approval) {
        throw new ApiError(403, "approval_required", "x", { permission: "till.cash_movement" });
      }
      return undefined;
    };
    const d = await openDialog();
    expect(within(d).getByText(/supervisor/i)).toBeInTheDocument(); // the cashier lacks till.cash_movement in /me
    await userEvent.type(within(d).getByLabelText("Amount"), "5");
    await userEvent.type(within(d).getByLabelText("Reason"), "float");
    await userEvent.click(within(d).getByRole("button", { name: "Record" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "sam");
    await userEvent.type(within(approval).getByLabelText("PIN"), "5678");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const posts = server.posts("/api/shifts/current/cash-movements");
    expect(posts).toHaveLength(2);
    expect(posts[1].json).toMatchObject({ kind: "paid_in", amount_minor: 500, approval: { username: "sam", pin: "5678" } });
    const keyOf = (i: number) => (posts[i].json as { idempotency_key: string }).idempotency_key;
    expect(keyOf(1)).toBe(keyOf(0));
  });

  it("an unknown outcome locks the form and offers only Retry, which reuses the key", async () => {
    let fail = true;
    server.hook = (c) => {
      if (c.path === "/api/shifts/current/cash-movements" && fail) {
        fail = false;
        throw new ApiError(0, "network_error", "x");
      }
      return undefined;
    };
    const d = await openDialog();
    await userEvent.type(within(d).getByLabelText("Amount"), "5");
    await userEvent.type(within(d).getByLabelText("Reason"), "float");
    await userEvent.click(within(d).getByRole("button", { name: "Record" }));
    expect(await within(d).findByRole("alert")).toHaveTextContent("did not answer");
    expect(within(d).getByLabelText("Amount")).toBeDisabled();
    expect(within(d).getByLabelText("Reason")).toBeDisabled();
    expect(within(d).getByRole("radio", { name: "Paid out" })).toBeDisabled();
    expect(within(d).queryByRole("button", { name: "Record" })).toBeNull();
    expect(within(d).getByRole("button", { name: "Cancel" })).toBeDisabled();
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "Cash movement" })).toBeInTheDocument();
    await userEvent.click(within(d).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const posts = server.posts("/api/shifts/current/cash-movements");
    expect(posts).toHaveLength(2);
    expect(posts[1].json).toEqual(posts[0].json);
  });

  it("after an unknown outcome a reopened dialog with the same entry reuses the key", async () => {
    server.hook = (c) => {
      if (c.path === "/api/shifts/current/cash-movements") throw new ApiError(502, "bad_gateway", "x");
      return undefined;
    };
    const first = await openDialog();
    await userEvent.type(within(first).getByLabelText("Amount"), "5");
    await userEvent.type(within(first).getByLabelText("Reason"), "float");
    await userEvent.click(within(first).getByRole("button", { name: "Record" }));
    await within(first).findByRole("button", { name: "Retry" });
    cleanup(); // the till screen is torn down with the outcome still unknown
    server.hook = () => undefined;
    const again = await openDialog();
    await userEvent.type(within(again).getByLabelText("Amount"), "5");
    await userEvent.type(within(again).getByLabelText("Reason"), "float");
    await userEvent.click(within(again).getByRole("button", { name: "Record" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const posts = server.posts("/api/shifts/current/cash-movements");
    expect(posts).toHaveLength(2);
    expect(posts[1].json).toEqual(posts[0].json);
  });

  /** The movement's requests get these answers in turn, then succeed. */
  function answers(...list: (ApiError | Promise<never>)[]) {
    server.hook = (c) => {
      const next = c.path === "/api/shifts/current/cash-movements" ? list.shift() : undefined;
      if (next instanceof ApiError) throw next;
      return next;
    };
  }
  const sentKeys = () =>
    server.posts("/api/shifts/current/cash-movements").map((p) => (p.json as { idempotency_key: string }).idempotency_key);
  async function record(d: HTMLElement) {
    await userEvent.type(within(d).getByLabelText("Amount"), "5");
    await userEvent.type(within(d).getByLabelText("Reason"), "float");
    await userEvent.click(within(d).getByRole("button", { name: "Record" }));
  }

  it.each([[403, "forbidden"], [409, "shift_closed"]])("a retry refused with %s after no answer keeps the key", async (status, code) => {
    answers(new ApiError(0, "network_error", "x"), new ApiError(status, code, "x"));
    const d = await openDialog();
    await record(d);
    await userEvent.click(await within(d).findByRole("button", { name: "Retry" }));
    await userEvent.click(await within(d).findByRole("button", { name: "Record" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sentKeys()).toHaveLength(3);
    expect(new Set(sentKeys()).size).toBe(1);
  });

  it("says that a repeated movement was already recorded, and closes only then", async () => {
    server.hook = (c) =>
      c.path === "/api/shifts/current/cash-movements" ? { id: "m1", replayed_at: "2026-12-21T09:30:00Z" } : undefined;
    const d = await openDialog();
    await record(d);
    expect(await within(d).findByRole("status")).toHaveTextContent(/Already recorded at .*9:30.AM; nothing new was recorded/);
    expect(within(d).queryByRole("button", { name: "Record" })).toBeNull();
    await userEvent.click(within(d).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("in a later shift an unanswered entry meets its old key and is told; entered again it is a new one", async () => {
    answers(new ApiError(0, "network_error", "x"));
    await record(await openDialog());
    await screen.findByRole("button", { name: "Retry" });
    cleanup();
    server.shift = { ...SHIFT, id: "sh2" };
    const first = sentKeys()[0];
    server.hook = (c) => // the server recorded the first one
      c.path === "/api/shifts/current/cash-movements"
        ? { id: "m1", replayed_at: (c.json as { idempotency_key: string }).idempotency_key === first ? "2026-12-21T09:30:00Z" : null }
        : undefined;
    const again = await openDialog();
    await record(again);
    expect(await within(again).findByRole("status")).toHaveTextContent(
      /Already recorded at .*9:30.AM; nothing new was recorded\. If this is a different one, enter it again\./,
    );
    expect(sentKeys()).toEqual([first, first]);
    await userEvent.click(within(again).getByRole("button", { name: "Done" }));
    await userEvent.click(screen.getByRole("button", { name: "Cash movement" }));
    await record(screen.getByRole("dialog", { name: "Cash movement" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull()); // recorded: it closes
    expect(sentKeys()).toHaveLength(3);
    expect(sentKeys()[2]).not.toBe(first);
  });

  it("a retry has the same key though the first request is answered meanwhile", async () => {
    let answer = (_: never) => {};
    answers(new Promise<never>((r) => (answer = r)), new ApiError(0, "network_error", "x"));
    await record(await openDialog());
    await waitFor(() => expect(sentKeys()).toHaveLength(1));
    cleanup(); // signed out and in again
    const d = await openDialog();
    await record(d);
    const retry = await within(d).findByRole("button", { name: "Retry" });
    await act(async () => answer({ id: "m1", replayed_at: null } as never));
    await userEvent.click(retry);
    await waitFor(() => expect(sentKeys()).toHaveLength(3));
    expect(new Set(sentKeys()).size).toBe(1);
  });

  it("a first refusal drops the key", async () => {
    answers(new ApiError(409, "shift_closed", "x"));
    const d = await openDialog();
    await record(d);
    await within(d).findByRole("alert");
    await userEvent.click(within(d).getByRole("button", { name: "Record" }));
    await waitFor(() => expect(sentKeys()).toHaveLength(2));
    expect(sentKeys()[1]).not.toBe(sentKeys()[0]);
  });

  it("cancelling an approval whose request is on its way leaves the outcome unknown", async () => {
    answers(new ApiError(403, "approval_required", "x"), new Promise<never>(() => {}));
    const d = await openDialog();
    await record(d);
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    await userEvent.type(within(approval).getByLabelText("Supervisor username"), "sam");
    await userEvent.type(within(approval).getByLabelText("PIN"), "5678");
    await userEvent.click(within(approval).getByRole("button", { name: "Approve" }));
    await waitFor(() => expect(sentKeys()).toHaveLength(2));
    await userEvent.click(within(approval).getByRole("button", { name: "Cancel" }));
    expect(await within(d).findByRole("alert")).toHaveTextContent("did not answer");
    await userEvent.click(within(d).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sentKeys()).toHaveLength(3);
    expect(new Set(sentKeys()).size).toBe(1);
  });

  it("cancelling the approval keeps the movement dialog open without an error", async () => {
    server.hook = (c) => {
      if (c.path === "/api/shifts/current/cash-movements") throw new ApiError(403, "approval_required", "x", { permission: "till.cash_movement" });
      return undefined;
    };
    const d = await openDialog();
    await userEvent.type(within(d).getByLabelText("Amount"), "5");
    await userEvent.type(within(d).getByLabelText("Reason"), "float");
    await userEvent.click(within(d).getByRole("button", { name: "Record" }));
    const approval = await screen.findByRole("dialog", { name: "Supervisor approval" });
    await userEvent.click(within(approval).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Supervisor approval" })).toBeNull());
    expect(screen.getByRole("dialog", { name: "Cash movement" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("refuses an amount with too many decimals", async () => {
    const d = await openDialog();
    await userEvent.type(within(d).getByLabelText("Amount"), "1.234");
    await userEvent.type(within(d).getByLabelText("Reason"), "x");
    expect(within(d).getByRole("button", { name: "Record" })).toBeDisabled();
  });
});
