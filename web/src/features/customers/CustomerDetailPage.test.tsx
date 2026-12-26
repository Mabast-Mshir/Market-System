import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { clearSessionKeys } from "../../app/clearKeys";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { adjustKeys } from "./adjustKey";
import { CustomerDetailPage } from "./CustomerDetailPage";
import { CUSTOMER, HISTORY, POINTS } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
type Call = [string, (RequestInit & { json?: any }) | undefined];
const calls = (method: string, path: string) =>
  (mocked.mock.calls as Call[]).filter(([p, i]) => p === path && (i?.method ?? "GET") === method).map(([, i]) => i?.json);
const BASE = `/api/customers/${CUSTOMER.id}`;
let customer: typeof CUSTOMER | Record<string, unknown>;
let adjustErrors: ApiError[];

beforeEach(() => {
  adjustKeys.clear();
  customer = { ...CUSTOMER };
  adjustErrors = [];
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit & { json?: any }) => {
    const key = `${init?.method ?? "GET"} ${path}`;
    if (key === `GET ${BASE}`) return customer;
    if (key === `GET ${BASE}/history`) return HISTORY;
    if (key === `GET ${BASE}/points`) return POINTS;
    if (key === `PUT ${BASE}`) return (customer = { ...customer, ...init!.json });
    if (key === `POST ${BASE}/export`) return { profile: { name: "Layla Hassan" }, sales: [] };
    if (key === `POST ${BASE}/delete`) return (customer = { ...CUSTOMER, name: null, phone: null, email: null, card_code: null, deleted: true });
    if (key === `POST ${BASE}/points/adjust`) {
      const e = adjustErrors.shift();
      if (e) throw e;
      return POINTS.entries[0];
    }
    throw new Error(`unexpected ${key}`);
  });
});
afterEach(() => vi.restoreAllMocks());

const routes = <Route path="/customers/:id" element={<CustomerDetailPage />} />;
const open = (permissions = ["customers.view", "customers.manage"]) =>
  renderAt(`/customers/${CUSTOMER.id}`, routes, permissions);

describe("CustomerDetailPage", () => {
  it("shows the profile, the purchases and the points ledger", async () => {
    open(["customers.view"]);
    expect(await screen.findByRole("heading", { name: "Layla Hassan" })).toBeInTheDocument();
    expect(await screen.findByText("R0001")).toBeInTheDocument();
    expect(await screen.findByText("Balance: 250 points")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Earned" })).toBeInTheDocument();
    for (const name of ["Edit", "Export data", "Delete customer", "Adjust points"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("edits through PUT with only the changed fields", async () => {
    open();
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const name = screen.getByLabelText("Name");
    await userEvent.clear(name);
    await userEvent.type(name, "Layla H{Enter}");
    await waitFor(() => expect(calls("PUT", BASE)).toEqual([{ name: "Layla H" }]));
    expect(await screen.findByRole("heading", { name: "Layla H" })).toBeInTheDocument();
  });

  it("export downloads the JSON from a blob and revokes the object URL", async () => {
    const blobs: Blob[] = [];
    URL.createObjectURL = vi.fn((b: Blob) => (blobs.push(b), "blob:x"));
    URL.revokeObjectURL = vi.fn();
    const clicked: Array<[string, string]> = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicked.push([this.href, this.download]);
    });
    open();
    await userEvent.click(await screen.findByRole("button", { name: "Export data" }));
    await waitFor(() => expect(clicked).toEqual([["blob:x", `customer-${CUSTOMER.id}.json`]]));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x");
    expect(JSON.parse(await blobs[0].text())).toEqual({ profile: { name: "Layla Hassan" }, sales: [] });
  });

  it("delete explains what is kept and requires a reason", async () => {
    open();
    await userEvent.click(await screen.findByRole("button", { name: "Delete customer" }));
    const dlg = screen.getByRole("dialog", { name: "Delete customer" });
    expect(dlg).toHaveTextContent("Past sales are kept");
    const submit = within(dlg).getByRole("button", { name: "Delete" });
    expect(submit).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Reason"), "   ");
    expect(submit).toBeDisabled();
    await userEvent.type(within(dlg).getByLabelText("Reason"), "asked");
    await userEvent.click(submit);
    await waitFor(() => expect(calls("POST", `${BASE}/delete`)).toEqual([{ reason: "asked" }]));
    expect(await screen.findByText("This customer was deleted")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete customer" })).toBeNull();
  });

  async function adjust(points: string, reason: string) {
    const form = await screen.findByRole("form", { name: "Adjust points" });
    const field = within(form).getByLabelText("Points (use - to take away)");
    await userEvent.clear(field);
    await userEvent.type(field, points);
    const why = within(form).getByLabelText("Reason");
    await userEvent.clear(why);
    await userEvent.type(why, reason);
    await userEvent.click(within(form).getByRole("button", { name: "Adjust points" }));
  }
  const keys = () => calls("POST", `${BASE}/points/adjust`).map((j) => j.idempotency_key);

  it("adjusts points with a fresh key each time", async () => {
    open();
    await adjust("-20", "correction");
    await waitFor(() => expect(keys()).toHaveLength(1));
    expect(calls("POST", `${BASE}/points/adjust`)[0]).toEqual({ points: -20, reason: "correction", idempotency_key: expect.any(String) });
    await adjust("-20", "correction");
    await waitFor(() => expect(keys()).toHaveLength(2));
    expect(keys()[0]).not.toBe(keys()[1]);
  });

  it("an unknown outcome keeps the key, even after leaving the page", async () => {
    adjustErrors = [new ApiError(0, "network_error", "x")];
    const first = open();
    await adjust("30", "goodwill");
    expect(await screen.findByRole("alert")).toHaveTextContent("may have been recorded");
    first.unmount();
    open();
    await adjust("30", "goodwill");
    await waitFor(() => expect(keys()).toHaveLength(2));
    expect(keys()[1]).toBe(keys()[0]);
  });

  it("a refused retry keeps the key of an unanswered adjustment", async () => {
    adjustErrors = [new ApiError(0, "network_error", "x"), new ApiError(401, "not_authenticated", "x")];
    open();
    for (let i = 1; i <= 3; i++) {
      await adjust("30", "goodwill");
      await waitFor(() => expect(keys()).toHaveLength(i));
    }
    expect(new Set(keys()).size).toBe(1);
  });

  it("an answer that comes after the page was left is not lost: the same entry is not recorded again", async () => {
    const usual = mocked.getMockImplementation()!;
    let answer = (_: unknown) => {};
    mocked.mockImplementation((path, init) => path.endsWith("/adjust") ? new Promise((r) => (answer = r)) : usual(path, init));
    const first = open();
    await adjust("30", "goodwill");
    await waitFor(() => expect(keys()).toHaveLength(1));
    first.unmount();
    clearSessionKeys();
    await act(async () => answer({ ...POINTS.entries[0], replayed_at: null }));
    mocked.mockImplementation(async (path, init) =>
      path.endsWith("/adjust") ? { ...POINTS.entries[0], replayed_at: "2026-12-20T09:30:00Z" } : usual(path, init));
    open();
    await adjust("30", "goodwill");
    expect(await screen.findByText(/Already recorded at .*; nothing new was recorded/)).toBeInTheDocument();
    await adjust("30", "goodwill"); // told so, the user means another one
    await waitFor(() => expect(keys()).toHaveLength(3));
    expect(keys()[1]).toBe(keys()[0]);
    expect(keys()[2]).not.toBe(keys()[0]);
  });

  it("a sign-out while it is being sent keeps the key", async () => {
    const usual = mocked.getMockImplementation()!;
    mocked.mockImplementation((path, init) => path.endsWith("/adjust") ? new Promise(() => {}) : usual(path, init));
    const first = open();
    await adjust("30", "goodwill");
    await waitFor(() => expect(keys()).toHaveLength(1));
    first.unmount();
    clearSessionKeys();
    mocked.mockImplementation(usual);
    open();
    await adjust("30", "goodwill");
    await waitFor(() => expect(keys()).toHaveLength(2));
    expect(keys()[1]).toBe(keys()[0]);
  });

  it("a refusal drops the key; a bad number is not sent", async () => {
    adjustErrors = [new ApiError(409, "points_insufficient", "x")];
    open();
    await adjust("-999", "x");
    expect(await screen.findByRole("alert")).toHaveTextContent("does not have enough points");
    await adjust("-999", "x");
    await waitFor(() => expect(keys()).toHaveLength(2));
    expect(keys()[1]).not.toBe(keys()[0]);
    for (const bad of ["0", "1.5", "abc"]) await adjust(bad, "x");
    expect(keys()).toHaveLength(2);
  });
});
