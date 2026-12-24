import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { clearSessionKeys } from "../../app/clearKeys";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { cardAdjustKeys } from "./cardAdjustKey";
import { CardLookupPage } from "./CardLookupPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);
beforeAll(() => initI18n("en"));

type Init = RequestInit & { json?: any };
const CARD = { id: "g1", kind: "gift_card", status: "active", balance_minor: 2000, expires_at: "2027-06-30T12:00:00Z", code_masked: "•••• 0001" };
let card: typeof CARD;
let adjustErrors: ApiError[];
const posts = (path: string) => (mocked.mock.calls as [string, Init | undefined][]).filter(([p, i]) => p === path && i?.method === "POST").map(([, i]) => i!.json);

beforeEach(() => {
  cardAdjustKeys.clear();
  card = { ...CARD };
  adjustErrors = [];
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: Init) => {
    if (path === "/api/stored-value/lookup") return card;
    if (path === "/api/gift-cards/g1/entries") {
      return { entries: [{ id: "e1", account_id: "g1", kind: "issued", amount_minor: 2000, balance_after: 2000, reason: null, created_at: "2026-12-21T09:00:00Z" }], next_cursor: null };
    }
    if (path === "/api/gift-cards/g1/block") return (card = { ...card, status: "blocked" });
    if (path === "/api/gift-cards/g1/unblock") return (card = { ...card, status: "active" });
    if (path === "/api/gift-cards/g1/adjust") {
      const e = adjustErrors.shift();
      if (e) throw e;
      card = { ...card, balance_minor: card.balance_minor + init!.json.amount_minor };
      return { id: "e2", account_id: "g1", kind: "adjusted", amount_minor: init!.json.amount_minor, balance_after: card.balance_minor, reason: init!.json.reason, created_at: "2026-12-21T10:00:00Z" };
    }
    throw new Error(`unexpected ${path}`);
  });
});

const open = () => renderAt("/gift-cards/lookup", <Route path="/gift-cards/lookup" element={<CardLookupPage />} />, ["gift_cards.manage"]);
async function lookUp() {
  await userEvent.type(screen.getByLabelText("Card code"), "GIFTCARD0001{Enter}");
  await screen.findByText("•••• 0001");
}

describe("CardLookupPage", () => {
  it("shows status, balance and history, with the code only in the request body", async () => {
    open();
    await lookUp();
    expect(posts("/api/stored-value/lookup")).toEqual([{ code: "GIFTCARD0001" }]);
    expect(screen.getByLabelText("Card code")).toHaveValue("");
    expect(screen.getByText("Active")).toBeInTheDocument();
    expect(screen.getAllByText("$20.00").length).toBeGreaterThan(0);
    expect(await screen.findByRole("cell", { name: "Issued" })).toBeInTheDocument();
    expect(mocked.mock.calls.map(([p]) => p).join()).not.toContain("GIFTCARD0001");
    expect(document.body.textContent).not.toContain("GIFTCARD0001");
  });

  it("blocks and unblocks with a reason", async () => {
    open();
    await lookUp();
    const form = screen.getByRole("form", { name: "Block card" });
    expect(within(form).getByRole("button", { name: "Block card" })).toBeDisabled();
    await userEvent.type(within(form).getByLabelText("Reason"), "lost{Enter}");
    expect(await screen.findByText("Blocked")).toBeInTheDocument();
    expect(posts("/api/gift-cards/g1/block")).toEqual([{ reason: "lost" }]);
    const back = screen.getByRole("form", { name: "Unblock card" });
    await userEvent.type(within(back).getByLabelText("Reason"), "found{Enter}");
    expect(await screen.findByText("Active")).toBeInTheDocument();
  });

  it("adjusts by a signed amount, reusing the key until the server answers", async () => {
    adjustErrors = [new ApiError(0, "network_error", "x")];
    open();
    await lookUp();
    const form = screen.getByRole("form", { name: "Adjust balance" });
    await userEvent.type(within(form).getByLabelText("Amount (use - to take off)"), "-5.00");
    await userEvent.type(within(form).getByLabelText("Reason"), "till error");
    await userEvent.click(within(form).getByRole("button", { name: "Adjust balance" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("may have been recorded");
    clearSessionKeys(); // a sign-out keeps a key whose outcome is unknown
    await userEvent.click(within(form).getByRole("button", { name: "Adjust balance" }));
    await waitFor(() => expect(within(form).getByRole("status")).toHaveTextContent("Balance adjusted"));
    const [a, b] = posts("/api/gift-cards/g1/adjust");
    expect(a).toMatchObject({ amount_minor: -500, reason: "till error" });
    expect(b.idempotency_key).toBe(a.idempotency_key);
    expect(screen.getAllByText("$15.00").length).toBeGreaterThan(0);
    expect(within(form).getByLabelText("Amount (use - to take off)")).toHaveValue("");
  });

  it("a retry has the same key though the first request is answered meanwhile", async () => {
    const usual = mocked.getMockImplementation()!;
    let answer = (_: unknown) => {};
    let sent = 0;
    mocked.mockImplementation((path, init) => {
      if (!path.endsWith("/adjust") || ++sent > 2) return usual(path, init);
      return sent === 1 ? new Promise((r) => (answer = r)) : Promise.reject(new ApiError(0, "network_error", "x"));
    });
    const submit = async () => {
      open();
      await lookUp();
      const form = screen.getByRole("form", { name: "Adjust balance" });
      await userEvent.type(within(form).getByLabelText("Amount (use - to take off)"), "-5.00");
      await userEvent.type(within(form).getByLabelText("Reason"), "till error");
      await userEvent.click(within(form).getByRole("button", { name: "Adjust balance" }));
      return form;
    };
    await submit();
    await waitFor(() => expect(sent).toBe(1));
    cleanup(); // signed out and in again
    clearSessionKeys();
    const form = await submit();
    await within(form).findByRole("alert");
    await act(async () => answer({ id: "e2", balance_after: 1500, replayed_at: null }));
    await userEvent.click(within(form).getByRole("button", { name: "Adjust balance" }));
    await within(form).findByRole("status");
    const keys = posts("/api/gift-cards/g1/adjust").map((p) => p.idempotency_key);
    expect(keys).toHaveLength(3);
    expect(new Set(keys).size).toBe(1);
  });

  it("says that a repeated adjustment was already recorded", async () => {
    const usual = mocked.getMockImplementation()!;
    mocked.mockImplementation(async (path, init) => {
      const answer = await usual(path, init);
      return path.endsWith("/adjust") ? { ...(answer as object), replayed_at: "2026-12-21T10:00:00Z" } : answer;
    });
    open();
    await lookUp();
    const form = screen.getByRole("form", { name: "Adjust balance" });
    await userEvent.type(within(form).getByLabelText("Amount (use - to take off)"), "-5.00");
    await userEvent.type(within(form).getByLabelText("Reason"), "till error");
    await userEvent.click(within(form).getByRole("button", { name: "Adjust balance" }));
    expect(await within(form).findByRole("status")).toHaveTextContent(/Already recorded at .*; nothing new was recorded/);
  });

  it("keeps the key of an unanswered adjustment when a retry is refused", async () => {
    adjustErrors = [new ApiError(0, "network_error", "x"), new ApiError(403, "forbidden", "x")];
    open();
    await lookUp();
    const form = screen.getByRole("form", { name: "Adjust balance" });
    await userEvent.type(within(form).getByLabelText("Amount (use - to take off)"), "-5.00");
    await userEvent.type(within(form).getByLabelText("Reason"), "till error");
    for (let i = 1; i <= 3; i++) {
      await userEvent.click(within(form).getByRole("button", { name: "Adjust balance" }));
      await waitFor(() => expect(posts("/api/gift-cards/g1/adjust")).toHaveLength(i));
      await within(form).findByRole(i < 3 ? "alert" : "status");
    }
    const keys = posts("/api/gift-cards/g1/adjust").map((p) => p.idempotency_key);
    expect(new Set(keys).size).toBe(1);
  });

  it("says when no card has the code, and when too many were tried", async () => {
    mocked.mockRejectedValueOnce(new ApiError(404, "stored_value_unknown", "x"));
    mocked.mockRejectedValueOnce(new ApiError(429, "lookup_throttled", "x"));
    open();
    await userEvent.type(screen.getByLabelText("Card code"), "NOSUCHCARD{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("No card has this code");
    await userEvent.type(screen.getByLabelText("Card code"), "NOSUCHCARD{Enter}");
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Too many unknown card codes — wait a few minutes"));
  });
});
