import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { TillsPage } from "./TillsPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const tills = () => [
  { id: "t1", code: "T1", name: "Front", is_active: true, has_device: false, device_registered_at: null },
  { id: "t2", code: "T2", name: "Back", is_active: false, has_device: true, device_registered_at: "2026-12-01T08:00:00Z" },
];
type Call = [string, (RequestInit & { json?: unknown }) | undefined];
const writes = () => (mocked.mock.calls as Call[]).filter(([, i]) => i?.method && i.method !== "GET");

beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/api/tills" && !init?.method) return tills();
    if (path === "/api/tills" && init?.method === "POST") return { ...tills()[0], id: "t9" };
    if (path.endsWith("/register-device")) return tills()[0];
    if (init?.method === "PATCH") return tills()[0];
    throw new Error(`unexpected ${path}`);
  });
});

const routes = <Route path="/tills" element={<TillsPage />} />;

describe("TillsPage", () => {
  it("lists tills with ltr codes", async () => {
    renderAt("/tills", routes, ["tills.manage"]);
    const cell = await screen.findByText("T1");
    expect(cell).toHaveAttribute("dir", "ltr");
    expect(within(screen.getByText("T2").closest("tr")!).getByText("Inactive")).toBeInTheDocument();
  });

  it("registers this browser after confirming", async () => {
    renderAt("/tills", routes, ["tills.manage"]);
    await userEvent.click(await screen.findByRole("button", { name: "Use this computer as till T1" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/stops working/)).toBeInTheDocument();
    expect(writes()).toHaveLength(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "Register this computer" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][0]).toBe("/api/tills/t1/register-device");
    expect(await screen.findByText("This browser is now till T1")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not register when the confirmation is cancelled", async () => {
    renderAt("/tills", routes, ["tills.manage"]);
    await userEvent.click(await screen.findByRole("button", { name: "Use this computer as till T1" }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(writes()).toHaveLength(0);
  });

  it("creates a till and shows the translated reserved-code error", async () => {
    renderAt("/tills", routes, ["tills.manage"]);
    await userEvent.click(await screen.findByRole("button", { name: "New till" }));
    await userEvent.type(screen.getByLabelText("Code"), "M");
    await userEvent.type(screen.getByLabelText("Name"), "Manual");
    mocked.mockImplementation(async (_path: string, init?: RequestInit) => {
      if (init?.method === "POST") throw new ApiError(422, "till_code_reserved", "Till code M is reserved");
      return tills();
    });
    await userEvent.click(screen.getByRole("button", { name: "Create till" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The code M is reserved for manual sales");
  });

  it("renames and deactivates", async () => {
    renderAt("/tills", routes, ["tills.manage"]);
    await userEvent.click(await screen.findByRole("button", { name: "Deactivate T1" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][1]!.json).toEqual({ is_active: false });
    await userEvent.click(screen.getByRole("button", { name: "Rename T1" }));
    const input = screen.getByLabelText("Name");
    await userEvent.clear(input);
    await userEvent.type(input, "Express");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes()).toHaveLength(2));
    expect(writes()[1][1]!.json).toEqual({ name: "Express" });
  });
});
