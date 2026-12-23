import { screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { initI18n } from "../../i18n";
import { renderAt, STORE } from "../products/testUtils";
import { UpcomingPricesPage } from "./UpcomingPricesPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

const item = (sku: string) => ({
  price_id: sku, product_id: `id-${sku}`, sku, name: `Name ${sku}`, current_minor: null, new_minor: 250,
  effective_from: "2099-01-01T01:00:00Z", effective_to: null, created_by_username: "mona",
});

beforeAll(() => initI18n("en"));
beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string) =>
    path.includes("cursor=") ? { items: [item("B2")], next_cursor: null } : { items: [item("A1")], next_cursor: "n" });
});

const show = () =>
  renderAt("/prices/upcoming", <Route path="/prices/upcoming" element={<UpcomingPricesPage />} />, ["catalogue.view"], {
    me: { id: "u1", username: "m", display_name: "Mona", role: "manager", permissions: ["catalogue.view"], store: { ...STORE, timezone: "Asia/Baghdad" } },
  });
const last = () => new URL(mocked.mock.calls.at(-1)![0], "http://x").searchParams;

describe("UpcomingPricesPage", () => {
  it("shows prices in store time and loads the next page", async () => {
    show();
    expect(await screen.findByText("Name A1")).toBeInTheDocument();
    expect(mocked.mock.calls[0][0]).toBe("/api/prices/upcoming");
    expect(screen.getByText(/4:00/)).toBeInTheDocument(); // 01:00Z is 04:00 in Baghdad
    await userEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("Name B2")).toBeInTheDocument();
    expect(last().get("cursor")).toBe("n");
  });

  it("asks for whole store days, the To day included", async () => {
    show();
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2099-01-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2099-01-31" } });
    await waitFor(() => expect(last().get("to")).toBe("2099-02-01T00:00:00+03:00"));
    expect(last().get("from")).toBe("2099-01-01T00:00:00+03:00");
  });

  it("covers 30 days when only From is given, and refuses a reversed range", async () => {
    show();
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2099-01-01" } });
    await waitFor(() => expect(last().get("to")).toBe("2099-01-31T00:00:00+03:00"));
    const calls = mocked.mock.calls.length;
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2098-01-01" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("on or after");
    expect(mocked.mock.calls.length).toBe(calls);
  });
});
