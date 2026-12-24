import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { clearSessionKeys } from "../../app/clearKeys";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { PriceListPage } from "./PriceListPage";
import { priceListKeys } from "./priceListKey";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const change = (sku: string) => ({
  product_id: sku, sku, current_minor: 100, new_minor: 150,
  effective_from: "2099-01-01T04:00:00Z", effective_to: null,
});
const good = { rows: 2, errors: [], changes: [change("A1"), change("A2")] };
const bad = {
  rows: 2,
  errors: [
    { line: 3, column: "price", code: "invalid_price", message: "server words" },
    { line: 5, column: "sku", code: "unknown_sku", message: "server words" },
  ],
  changes: [],
};

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  priceListKeys.clear();
});

const show = () =>
  renderAt("/price-lists", <Route path="/price-lists" element={<PriceListPage />} />, ["prices.edit", "catalogue.view"]);
const file = () => new File(["sku,price,effective_from\n"], "prices.csv", { type: "text/csv" });
const pick = () => userEvent.upload(screen.getByLabelText("CSV file"), file());
const paths = () => mocked.mock.calls.map((c) => c[0]);
const bodyOf = (i: number) => (mocked.mock.calls[i][1] as ApiInit).body as FormData;

describe("PriceListPage", () => {
  it("renders errors with their line numbers and cannot schedule", async () => {
    mocked.mockResolvedValue(bad);
    show();
    await pick();
    const cells = await screen.findAllByRole("row");
    expect(within(cells[1]).getByText("3")).toBeInTheDocument();
    expect(within(cells[2]).getByText("5")).toBeInTheDocument();
    expect(screen.queryByText("server words")).toBeNull();
    expect(screen.getByRole("button", { name: /Schedule/ })).toBeDisabled();
    expect(paths()).toEqual(["/api/price-lists/check"]);
  });

  it("shows the changes, applies with expected_rows, and cancels the list", async () => {
    mocked.mockImplementation(async (path: string) => {
      if (path.endsWith("/check")) return good;
      if (path.endsWith("/apply")) return { scheduled: 2, batch_id: "b-123" };
      return { cancelled: 2 };
    });
    show();
    await pick();
    expect(await screen.findByText("A2")).toBeInTheDocument();
    expect(screen.getAllByText("$1.50")).toHaveLength(2);
    await userEvent.click(screen.getByRole("button", { name: "Schedule 2 price changes" }));
    expect(await screen.findByText("b-123")).toBeInTheDocument();
    expect(paths()[1]).toBe("/api/price-lists/apply");
    expect(bodyOf(1).get("expected_rows")).toBe("2");
    expect(bodyOf(1).get("file")).toBeInstanceOf(File);
    await userEvent.click(screen.getByRole("button", { name: "Cancel this list" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel this list" }));
    expect(await screen.findByText("Cancelled 2 price changes that had not started.")).toBeInTheDocument();
    expect(paths()[2]).toBe("/api/price-lists/b-123/cancel");
  });

  it("re-runs the check on 409 price_list_changed", async () => {
    let checks = 0;
    mocked.mockImplementation(async (path: string) => {
      if (path.endsWith("/check")) return ++checks === 1 ? good : { ...good, rows: 1, changes: [change("A1")] };
      throw new ApiError(409, "price_list_changed", "changed", { rows: 1 });
    });
    show();
    await pick();
    await userEvent.click(await screen.findByRole("button", { name: "Schedule 2 price changes" }));
    expect(await screen.findByRole("button", { name: "Schedule 1 price change" })).toBeEnabled();
    expect(screen.getByRole("alert")).toHaveTextContent("check it again");
    expect(paths()).toEqual(["/api/price-lists/check", "/api/price-lists/apply", "/api/price-lists/check"]);
  });

  it("shows the errors when apply itself finds the file invalid", async () => {
    mocked.mockImplementation(async (path: string) => {
      if (path.endsWith("/check")) return good;
      throw new ApiError(422, "price_list_invalid", "bad", { rows: 2, errors: bad.errors });
    });
    show();
    await pick();
    await userEvent.click(await screen.findByRole("button", { name: "Schedule 2 price changes" }));
    await waitFor(() => expect(screen.getByRole("button", { name: /Schedule/ })).toBeDisabled());
    expect(screen.getByText("5")).toBeInTheDocument();
  });

  const ids = () => mocked.mock.calls.flatMap((c, i) => (c[0].endsWith("/apply") ? [bodyOf(i).get("batch_id")] : []));
  const schedule = () => userEvent.click(screen.getByRole("button", { name: "Schedule 2 price changes" }));
  const MAYBE = /may already have been scheduled/;

  /** check succeeds; each apply fails with the next error, then succeeds. */
  function applyFails(...errors: ApiError[]) {
    mocked.mockImplementation(async (path: string) => {
      if (path.endsWith("/check")) return good;
      const e = errors.shift();
      if (e) throw e;
      return { scheduled: 2, batch_id: "b-123" };
    });
  }

  it.each([
    new ApiError(0, "network_error", "gone"),
    new ApiError(500, "internal_error", "boom"),
    new ApiError(504, "http_504", "timeout"),
    new ApiError(200, "invalid_response", "html"),
  ])("warns after an unknown outcome ($status) and retries with the same batch id", async (failure) => {
    applyFails(failure);
    show();
    await pick();
    await screen.findByText("A1");
    expect(screen.queryByText(MAYBE)).toBeNull();
    await schedule();
    expect(await screen.findByText(MAYBE)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Upcoming prices" })).toHaveAttribute("href", "/prices/upcoming");
    await schedule();
    expect(await screen.findByText("b-123")).toBeInTheDocument();
    expect(screen.queryByText(MAYBE)).toBeNull();
    expect(ids()).toHaveLength(2);
    expect(ids()[0]).toMatch(/^[0-9a-f-]{36}$/);
    expect(ids()[1]).toBe(ids()[0]);
  });

  it("keeps the id over leaving the page and signing out, for the same file only", async () => {
    applyFails(new ApiError(0, "network_error", "gone"));
    const first = show();
    await pick();
    await screen.findByText("A1");
    await schedule();
    await screen.findByText(MAYBE);
    first.unmount();
    clearSessionKeys();
    show();
    await pick();
    expect(await screen.findByText(MAYBE)).toBeInTheDocument();
    await screen.findByText("A1");
    await schedule();
    await screen.findByText("b-123");
    expect(ids()[1]).toBe(ids()[0]);
  });

  it.each([[401, "not_authenticated"], [403, "forbidden"], [409, "price_list_changed"]])(
    "a retry refused with %s after no answer keeps the id", async (status, code) => {
      applyFails(new ApiError(0, "network_error", "gone"), new ApiError(status, code, "x"));
      show();
      await pick();
      await screen.findByText("A1");
      for (let i = 1; i <= 3; i++) {
        await waitFor(() => expect(screen.getByRole("button", { name: "Schedule 2 price changes" })).toBeEnabled());
        await schedule();
        await waitFor(() => expect(ids()).toHaveLength(i));
        if (i < 3) expect(await screen.findByText(MAYBE)).toBeInTheDocument();
      }
      await screen.findByText("b-123");
      expect(new Set(ids()).size).toBe(1);
    },
  );

  it("says that a repeated list was already scheduled", async () => {
    mocked.mockImplementation(async (path: string) =>
      path.endsWith("/check") ? good : { scheduled: 2, batch_id: "b-123", replayed_at: "2026-12-20T09:30:00Z" });
    show();
    await pick();
    await screen.findByText("A1");
    await schedule();
    expect(await screen.findByText(/Already recorded at .*; nothing new was recorded/)).toBeInTheDocument();
  });

  it("takes idempotency_conflict as the answer: the unanswered list was stored", async () => {
    applyFails(new ApiError(0, "network_error", "gone"), new ApiError(409, "idempotency_conflict", "x"));
    show();
    await pick();
    await screen.findByText("A1");
    await schedule();
    await screen.findByText(MAYBE);
    await schedule();
    await waitFor(() => expect(screen.queryByText(MAYBE)).toBeNull());
    await schedule();
    await screen.findByText("b-123");
    expect(ids()[1]).toBe(ids()[0]);
    expect(ids()[2]).not.toBe(ids()[0]);
  });

  it("another file in between does not push out the id of an unanswered one", async () => {
    applyFails(new ApiError(0, "network_error", "gone"));
    show();
    for (const content of ["one", "two", "one"]) {
      await userEvent.upload(screen.getByLabelText("CSV file"), new File([content], "p.csv", { type: "text/csv" }));
      await screen.findByText("A1");
      await schedule();
      await screen.findByText(content === "one" && ids().length === 1 ? MAYBE : "b-123");
    }
    expect(ids()[2]).toBe(ids()[0]);
    expect(ids()[1]).not.toBe(ids()[0]);
  });

  it("uses a new batch id for a new file, and after success", async () => {
    applyFails();
    show();
    for (const content of ["one", "two", "two"]) {
      await userEvent.upload(screen.getByLabelText("CSV file"), new File([content], "p.csv", { type: "text/csv" }));
      await screen.findByText("A1");
      await schedule();
      await screen.findByText("b-123");
    }
    expect(new Set(ids()).size).toBe(3);
  });
});
