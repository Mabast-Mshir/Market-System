import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { ImportPage } from "./ImportPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
});

const routes = <Route path="/import" element={<ImportPage />} />;
const file = () => new File(["sku,name\nA,B\n"], "products.csv", { type: "text/csv" });
const report = { valid: true, rows: 3, creates: 2, updates: 1, price_changes: 1, errors: [] };

describe("ImportPage", () => {
  it("renders error rows from an invalid dry run and keeps Import disabled", async () => {
    const bad = {
      valid: false, rows: 2, creates: 0, updates: 0, price_changes: 0,
      errors: [{ line: 3, column: "price", code: "some_future_code", message: "Bad <i>price</i>" }],
    };
    mocked.mockImplementation(async () => { throw new ApiError(422, "import_invalid", "The file has errors", bad); });
    renderAt("/import", routes, ["catalogue.import"]);
    await userEvent.upload(screen.getByLabelText("CSV file"), file());
    const cell = await screen.findByText("Bad <i>price</i>");
    expect(cell).toHaveAttribute("dir", "auto");
    const row = cell.closest("tr")!;
    expect(within(row).getByText("3")).toBeInTheDocument();
    expect(within(row).getByText("price")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
    expect(screen.getByText(/The file has 1 error\./)).toBeInTheDocument();
    const [path, init] = mocked.mock.calls[0];
    expect(path).toBe("/api/catalogue/import?dry_run=true");
    expect((init as { method: string }).method).toBe("POST");
    expect((init as { body: FormData }).body.get("file")).toBeInstanceOf(File);
  });

  it("shows row errors in the user's language by code, the server text only as fallback", async () => {
    const bad = {
      valid: false, rows: 2, creates: 0, updates: 0, price_changes: 0,
      errors: [
        { line: 2, column: "price", code: "invalid_price", message: "Invalid price '250,000'" },
        { line: 3, column: "unit_type", code: "unit_type_locked", message: "server words" },
      ],
    };
    mocked.mockImplementation(async () => { throw new ApiError(422, "import_invalid", "The file has errors", bad); });
    await initI18n("ar");
    try {
      renderAt("/import", routes, ["catalogue.import"]);
      await userEvent.upload(screen.getByLabelText("ملف CSV"), file());
      expect(await screen.findByText(/سعر غير صالح/)).toBeInTheDocument();
      expect(screen.getByText(/لا يمكن تغيير نوع الوحدة/)).toBeInTheDocument();
      expect(screen.queryByText("server words")).toBeNull();
      expect(screen.queryByText(/Invalid price/)).toBeNull();
    } finally {
      await initI18n("en");
    }
  });

  it("enables Import for a valid dry run and posts dry_run=false", async () => {
    mocked.mockResolvedValue(report);
    renderAt("/import", routes, ["catalogue.import"]);
    await userEvent.upload(screen.getByLabelText("CSV file"), file());
    const button = screen.getByRole("button", { name: "Import" });
    await waitFor(() => expect(button).toBeEnabled());
    expect(screen.getByText("Rows").nextSibling).toHaveTextContent("3");
    await userEvent.click(button);
    await waitFor(() => expect(mocked).toHaveBeenCalledTimes(2));
    expect(mocked.mock.calls[1][0]).toBe("/api/catalogue/import?dry_run=false");
    expect(await screen.findByText("Import complete")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
  });

  it("runs a new dry run when the same file is picked again", async () => {
    mocked.mockResolvedValue(report);
    renderAt("/import", routes, ["catalogue.import"]);
    const f = file();
    await userEvent.upload(screen.getByLabelText("CSV file"), f);
    await waitFor(() => expect(mocked).toHaveBeenCalledTimes(1));
    await userEvent.upload(screen.getByLabelText("CSV file"), f);
    await waitFor(() => expect(mocked).toHaveBeenCalledTimes(2));
  });

  it("shows the error rows when the commit itself fails as import_invalid, and disables Import", async () => {
    const bad = {
      valid: false, rows: 3, creates: 0, updates: 0, price_changes: 0,
      errors: [{ line: 2, column: "sku", code: "sku_taken", message: "Changed since the check" }],
    };
    mocked.mockImplementation(async (path: string) => {
      if (String(path).includes("dry_run=false")) throw new ApiError(422, "import_invalid", "bad", bad);
      return report;
    });
    renderAt("/import", routes, ["catalogue.import"]);
    await userEvent.upload(screen.getByLabelText("CSV file"), file());
    const button = screen.getByRole("button", { name: "Import" });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.click(button);
    expect(await screen.findByText("That SKU is already in use")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
    expect(screen.queryByText("Import complete")).toBeNull();
  });

  it("shows a friendly message when the file is too large", async () => {
    mocked.mockImplementation(async () => { throw new ApiError(413, "file_too_large", "big"); });
    renderAt("/import", routes, ["catalogue.import"]);
    await userEvent.upload(screen.getByLabelText("CSV file"), file());
    expect(await screen.findByRole("alert")).toHaveTextContent("That file is too large");
  });

  it("links the export as a plain download", () => {
    renderAt("/import", routes, ["catalogue.import"]);
    const link = screen.getByRole("link", { name: "Export products" });
    expect(link).toHaveAttribute("href", "/api/catalogue/export.csv");
    expect(mocked).not.toHaveBeenCalled();
  });
});
