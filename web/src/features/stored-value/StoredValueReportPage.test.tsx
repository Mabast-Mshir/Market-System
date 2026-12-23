import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { StoredValueReportPage } from "./StoredValueReportPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);
beforeAll(() => initI18n("en"));

const kind = (over: Record<string, number> = {}) => ({ issued_minor: 0, loaded_minor: 0, redeemed_minor: 0, refunded_minor: 0, expired_minor: 0, adjusted_minor: 0, ...over });
beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async () => ({
    as_of: "2026-12-21T12:00:00Z",
    outstanding: { gift_card_minor: 12000, store_credit_minor: 750, accounts: 4 },
    period: { from: "2026-12-01", to: "2026-12-21", gift_card: kind({ issued_minor: 5000, redeemed_minor: 1300, adjusted_minor: -200 }), store_credit: kind({ issued_minor: 750 }) },
    points: { outstanding_points: 340, outstanding_value_minor: 340 },
  }));
});

const open = () => renderAt("/reports/stored-value", <Route path="/reports/stored-value" element={<StoredValueReportPage />} />, ["reports.view"]);
const paths = () => mocked.mock.calls.map(([p]) => p as string);
const row = (table: string, name: string) => within(screen.getByRole("table", { name: table })).getByRole("row", { name: new RegExp(`^${name}`) });

describe("StoredValueReportPage", () => {
  it("shows what is owed by kind, the period's movements and the points", async () => {
    open();
    await screen.findByRole("table", { name: "Owed now" });
    expect(row("Owed now", "Gift cards")).toHaveTextContent("$120.00");
    expect(row("Owed now", "Store credit")).toHaveTextContent("$7.50");
    expect(row("Owed now", "Total")).toHaveTextContent("$127.50");
    expect(row("Movements in the period", "Issued")).toHaveTextContent("$50.00$7.50");
    expect(row("Movements in the period", "Redeemed")).toHaveTextContent("$13.00");
    expect(row("Movements in the period", "Adjustments")).toHaveTextContent("-$2.00");
    expect(row("Points outstanding", "Points")).toHaveTextContent("340");
    expect(row("Points outstanding", "Value")).toHaveTextContent("$3.40");
    expect(paths()[0]).toMatch(/^\/api\/reports\/stored-value\?from=\d{4}-\d{2}-\d{2}&to=\d{4}-\d{2}-\d{2}$/);
  });

  it("asks again for the chosen days", async () => {
    open();
    await screen.findByRole("table", { name: "Owed now" });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-12-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-12-05" } });
    await waitFor(() => expect(paths()).toContain("/api/reports/stored-value?from=2026-12-01&to=2026-12-05"));
  });
});
