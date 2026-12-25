import { screen, waitFor, within } from "@testing-library/react";
import { onlineManager } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError, type ApiInit } from "../../api/client";
import { clearSessionKeys } from "../../app/clearKeys";
import { initI18n } from "../../i18n";
import { supplyKey } from "../goods-in/receiptData";
import { renderAt } from "../products/testUtils";
import { SupplyImportPage } from "./SupplyImportPage";
import { supplyImportKeys } from "./supplyImportKey";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const good = { rows: 5, errors: [], offers_added: 3, offers_changed: 1, levels_changed: 2, expiry_changed: 0 };
const none = { rows: 5, errors: [], offers_added: 0, offers_changed: 0, levels_changed: 0, expiry_changed: 0 };
const bad = {
  ...none,
  errors: [
    { line: 3, column: "supplier_code", code: "unknown_supplier", message: "server words" },
    { line: 7, column: "case_barcode", code: "case_pack_size", message: "server words" },
  ],
};
const done = { batch_id: "b-1", rows: 5, offers_added: 3, offers_changed: 1, levels_changed: 2, expiry_changed: 0, replayed_at: null };
const GONE = () => new ApiError(0, "network_error", "gone");

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  supplyImportKeys.clear();
});

const show = () =>
  renderAt("/supply/import", <Route path="/supply/import" element={<SupplyImportPage />} />, ["suppliers.manage"]);
const pick = (content = "sku\n") =>
  userEvent.upload(screen.getByLabelText("CSV file"), new File([content], "supply.csv", { type: "text/csv" }));
const importButton = () => screen.findByRole("button", { name: "Import" });
const press = async () => {
  await waitFor(async () => expect(await importButton()).toBeEnabled());
  await userEvent.click(await importButton());
};
const bodies = () => mocked.mock.calls.filter((c) => c[0].endsWith("/apply")).map((c) => (c[1] as ApiInit).body as FormData);
const ids = () => bodies().map((b) => b.get("batch_id"));
const MAYBE = /may already have been imported/;

/** The check says `checked`; each apply fails with the next error, then succeeds. */
function server(checked: object | object[], ...failures: ApiError[]) {
  const checks = Array.isArray(checked) ? [...checked] : [checked];
  mocked.mockImplementation(async (path: string) => {
    if (path.endsWith("/check")) return checks.length > 1 ? checks.shift() : checks[0];
    const e = failures.shift();
    if (e) throw e;
    return done;
  });
}

describe("SupplyImportPage", () => {
  it("offers the export as the template and advises closing hours for large files", () => {
    show();
    expect(screen.getByRole("link", { name: "Export current data" })).toHaveAttribute("href", "/api/supply/export");
    expect(screen.getByText(/when the shop is closed/)).toBeInTheDocument();
    expect(screen.getByText(/in grams/)).toBeInTheDocument();
  });

  it("shows the errors with their lines and cannot import", async () => {
    server(bad);
    show();
    await pick();
    const rows = await screen.findAllByRole("row");
    expect(within(rows[1]).getByText("3")).toBeInTheDocument();
    expect(within(rows[1]).getByText("No supplier has this code")).toBeInTheDocument();
    expect(within(rows[2]).getByText("7")).toBeInTheDocument();
    expect(screen.queryByText("server words")).toBeNull();
    expect(await importButton()).toBeDisabled();
    expect(bodies()).toEqual([]);
  });

  it("shows what will change before anything is applied, then applies with expected_rows", async () => {
    server(good);
    show();
    await pick();
    const value = (label: string) => screen.getByText(label).nextElementSibling;
    expect(await screen.findByText("What will change")).toBeInTheDocument();
    expect(value("Supplier products added")).toHaveTextContent("3");
    expect(value("Supplier products changed")).toHaveTextContent("1");
    expect(value("Products with new stock levels")).toHaveTextContent("2");
    expect(bodies()).toEqual([]);
    await press();
    expect(await screen.findByText("Import complete")).toBeInTheDocument();
    expect(bodies()[0].get("expected_rows")).toBe("5");
    expect(bodies()[0].get("file")).toBeInstanceOf(File);
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
  });

  it("does not import a file that changes nothing", async () => {
    server(none);
    show();
    await pick();
    expect(await screen.findByText(/This file changes nothing/)).toBeInTheDocument();
    expect(await importButton()).toBeDisabled();
  });

  it.each([GONE(), new ApiError(500, "internal_error", "boom"), new ApiError(200, "invalid_response", "html")])(
    "keeps the batch id after an unknown outcome ($status)", async (failure) => {
      server(good, failure);
      show();
      await pick();
      await press();
      expect(await screen.findByText(MAYBE)).toBeInTheDocument();
      await press();
      expect(await screen.findByText("Import complete")).toBeInTheDocument();
      expect(screen.queryByText(MAYBE)).toBeNull();
      expect(ids()).toHaveLength(2);
      expect(ids()[0]).toMatch(/^[0-9a-f-]{36}$/);
      expect(ids()[1]).toBe(ids()[0]);
    },
  );

  // If the first attempt was recorded, the file changes nothing any more, or no longer fits.
  it.each([["changes nothing", none], ["has errors", bad]])(
    "after leaving and signing out, the same file goes out under its id, even when it now %s", async (_, later) => {
      server([good, later], GONE());
      const first = show();
      await pick();
      await press();
      await screen.findByText(MAYBE);
      first.unmount();
      clearSessionKeys();
      show();
      await pick();
      expect(await screen.findByText(MAYBE)).toBeInTheDocument();
      await press();
      await screen.findByText("Import complete");
      expect(ids()[1]).toBe(ids()[0]);
    },
  );

  it.each([[401, "not_authenticated"], [409, "supply_import_changed"], [422, "supply_import_invalid"]])(
    "a retry refused with %s after no answer keeps the id", async (status, code) => {
      server(good, GONE(), new ApiError(status, code, "x", { rows: 5, errors: [] }));
      show();
      await pick();
      for (let i = 1; i <= 3; i++) {
        await press();
        await waitFor(() => expect(ids()).toHaveLength(i));
        if (i < 3) expect(await screen.findByText(MAYBE)).toBeInTheDocument();
      }
      await screen.findByText("Import complete");
      expect(new Set(ids()).size).toBe(1);
    },
  );

  it("says so when the server had recorded it before", async () => {
    mocked.mockImplementation(async (path: string) =>
      path.endsWith("/check") ? good : { ...done, replayed_at: "2026-12-20T09:30:00Z" });
    show();
    await pick();
    await press();
    expect(await screen.findByText(/Already recorded at .*; nothing new was recorded/)).toBeInTheDocument();
    expect(screen.queryByText("Import complete")).toBeNull();
  });

  it("checks again when the file no longer has the rows that were checked", async () => {
    server(good, new ApiError(409, "supply_import_changed", "changed", { rows: 4 }));
    show();
    await pick();
    await press();
    expect(await screen.findByText(/check it again/)).toBeInTheDocument();
    await waitFor(() => expect(mocked.mock.calls.filter((c) => c[0].endsWith("/check"))).toHaveLength(2));
  });

  it("shows the errors found when applying, and takes a new id next time", async () => {
    server(good, new ApiError(422, "supply_import_invalid", "bad", { rows: 5, errors: bad.errors }));
    show();
    await pick();
    await press();
    expect(await screen.findByText("No supplier has this code")).toBeInTheDocument();
    expect(await importButton()).toBeDisabled();
    await pick();
    await press();
    await screen.findByText("Import complete");
    expect(ids()[1]).not.toBe(ids()[0]);
  });
});

describe("SupplyImportPage file", () => {
  it("reads the file once, and applies the bytes that were checked", async () => {
    server(good);
    show();
    let content = "first";
    const read = vi.fn(async () => new TextEncoder().encode(content).buffer);
    const picked = Object.defineProperty(new File(["x"], "supply.csv", { type: "text/csv" }), "arrayBuffer", { value: read });
    await userEvent.upload(screen.getByLabelText("CSV file"), picked);
    content = "saved again meanwhile";
    await press();
    await screen.findByText("Import complete");
    expect(read).toHaveBeenCalledTimes(1);
    const files = mocked.mock.calls.map((c) => ((c[1] as ApiInit).body as FormData).get("file") as File);
    expect(files.map((f) => f.name)).toEqual(["supply.csv", "supply.csv"]);
    expect(await Promise.all(files.map((f) => f.text()))).toEqual(["first", "first"]);
  });

  it("says so when the file cannot be read", async () => {
    server(good);
    show();
    const gone = Object.defineProperty(new File(["x"], "supply.csv", { type: "text/csv" }), "arrayBuffer", {
      value: async () => { throw new DOMException("gone", "NotReadableError"); },
    });
    await userEvent.upload(screen.getByLabelText("CSV file"), gone);
    expect(await screen.findByRole("alert")).toHaveTextContent("The file could not be read");
    expect(mocked).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });

  it("offers to check again when the check got no answer", async () => {
    let offline = true;
    mocked.mockImplementation(async () => {
      if (offline) throw GONE();
      return good;
    });
    show();
    await pick();
    const again = await screen.findByRole("button", { name: "Check again" });
    offline = false;
    await userEvent.click(again);
    expect(await screen.findByText("What will change")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });

  it("moves the focus to the result when the Import button goes", async () => {
    server(good);
    show();
    await pick();
    await press();
    await screen.findByText("Import complete");
    expect(screen.getByRole("status")).toHaveFocus();
  });
});

describe("SupplyImportPage and the rest", () => {
  afterEach(() => onlineManager.setOnline(true));
  it("the page that receives goods reads the packs again", async () => {
    server(good);
    const { queryClient } = show();
    queryClient.setQueryData(supplyKey("p1"), {});
    await pick();
    await press();
    await screen.findByText("Import complete");
    expect(queryClient.getQueryState(supplyKey("p1"))!.isInvalidated).toBe(true);
  });

  it("without a connection neither the check nor the import waits in silence, and both have a time limit", async () => {
    server(good, GONE());
    show();
    onlineManager.setOnline(false);
    await pick();
    await press();
    expect(await screen.findByText(MAYBE)).toBeInTheDocument();
    expect(mocked.mock.calls).toHaveLength(2);
    for (const [path, init] of mocked.mock.calls) expect(init?.signal, path).toBeDefined();
  });
});
