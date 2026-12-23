import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route, useLocation } from "react-router-dom";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { CustomerListPage } from "./CustomerListPage";
import { CUSTOMER } from "./testData";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
type Call = [string, (RequestInit & { json?: any }) | undefined];
const searches = () => (mocked.mock.calls as Call[]).filter(([p]) => p === "/api/customers/search").map(([, i]) => i!.json);

beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit & { json?: unknown }) => {
    if (path === "/api/customers/search") {
      const { cursor } = init!.json as { cursor: string | null };
      return cursor ? { items: [{ ...CUSTOMER, id: "c2", name: "Omar" }], next_cursor: null } : { items: [CUSTOMER], next_cursor: "n1" };
    }
    throw new Error(`unexpected ${path}`);
  });
});

function Where() {
  const l = useLocation();
  return <output data-testid="where">{l.pathname + l.search + JSON.stringify(l.state)}</output>;
}
const routes = <Route path="/customers" element={<><CustomerListPage /><Where /></>} />;

describe("CustomerListPage", () => {
  it("searches by POST body; nothing typed reaches the URL or router state", async () => {
    renderAt("/customers", routes, ["customers.view"]);
    expect(await screen.findByRole("link", { name: "Layla Hassan" })).toHaveAttribute("href", `/customers/${CUSTOMER.id}`);
    await userEvent.type(screen.getByRole("searchbox"), "07700 900111{Enter}");
    await waitFor(() => expect(searches()).toContainEqual({ q: "07700 900111", cursor: null }));
    expect((mocked.mock.calls as Call[]).every(([p]) => !p.includes("?"))).toBe(true);
    expect(screen.getByTestId("where")).toHaveTextContent("/customersnull");
  });

  it("loads more with the cursor, still in the body", async () => {
    renderAt("/customers", routes, ["customers.view"]);
    await userEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("link", { name: "Omar" })).toBeInTheDocument();
    expect(searches()).toContainEqual({ q: null, cursor: "n1" });
  });

  it("shows the masked card and the phone in a left-to-right cell", async () => {
    renderAt("/customers", routes, ["customers.view"]);
    const row = (await screen.findByRole("link", { name: "Layla Hassan" })).closest("tr")!;
    expect(within(row).getByText("07700 900111")).toHaveAttribute("dir", "ltr");
    expect(within(row).getByText("•••• ER77")).toHaveAttribute("dir", "ltr");
  });
});
