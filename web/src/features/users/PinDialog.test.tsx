import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { UsersPage } from "./UsersPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const users = [{ id: "u1", username: "mona", display_name: "Mona", role: "cashier", is_active: true, locked: false }];
type Call = [string, (RequestInit & { json?: unknown }) | undefined];
const puts = () => (mocked.mock.calls as Call[]).filter(([, i]) => i?.method === "PUT");

beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/api/users" && !init?.method) return users;
    if (path === "/api/roles") return [{ code: "cashier", name: "Cashier", permissions: [] }];
    if (path.endsWith("/pin")) return undefined;
    throw new Error(`unexpected ${path}`);
  });
});

const routes = <Route path="/users" element={<UsersPage />} />;
const PERMS = ["users.manage", "roles.manage"];
const open = async () => userEvent.click(await screen.findByRole("button", { name: "Set PIN for mona" }));

describe("Set PIN dialog", () => {
  it("has a numeric, non-autocompleting password input and sends the PIN with PUT", async () => {
    renderAt("/users", routes, PERMS);
    await open();
    const input = within(screen.getByRole("dialog")).getByLabelText("PIN");
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("inputmode", "numeric");
    expect(input).toHaveAttribute("autocomplete", "off");
    await userEvent.type(input, "4821");
    await userEvent.click(screen.getByRole("button", { name: "Save PIN" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][0]).toBe("/api/users/u1/pin");
    expect(puts()[0][1]!.json).toEqual({ pin: "4821" });
    expect(await screen.findByText("PIN saved for mona")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("only allows 4 to 8 digits", async () => {
    renderAt("/users", routes, PERMS);
    await open();
    const input = screen.getByLabelText("PIN");
    await userEvent.type(input, "12a3");
    expect(input).toHaveValue("123");
    expect(screen.getByRole("button", { name: "Save PIN" })).toBeDisabled();
  });

  it("PIN dialog never keeps the PIN after close", async () => {
    const { queryClient } = renderAt("/users", routes, PERMS);
    await open();
    await userEvent.type(screen.getByLabelText("PIN"), "4821");
    await userEvent.click(screen.getByRole("button", { name: "Save PIN" }));
    await waitFor(() => expect(puts()).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await open();
    expect(screen.getByLabelText("PIN")).toHaveValue("");
    await userEvent.type(screen.getByLabelText("PIN"), "9999");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await open();
    expect(screen.getByLabelText("PIN")).toHaveValue("");
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(0));
  });

  it("clears the PIN and shows a translated error on failure", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "PUT") throw new ApiError(422, "pin_invalid", "x");
      if (path === "/api/roles") return [];
      return users;
    });
    renderAt("/users", routes, PERMS);
    await open();
    await userEvent.type(screen.getByLabelText("PIN"), "4821");
    await userEvent.click(screen.getByRole("button", { name: "Save PIN" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The PIN must be 4 to 8 digits");
    expect(screen.getByLabelText("PIN")).toHaveValue("");
  });

  it("the PIN is held only in the mutation while pending and is gone from every cache and store afterwards", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}));
    let release!: () => void;
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "PUT") {
        await new Promise<void>((r) => { release = r; });
        return undefined;
      }
      if (path === "/api/roles") return [];
      return users;
    });
    const { queryClient } = renderAt("/users", routes, PERMS);
    await open();
    await userEvent.type(screen.getByLabelText("PIN"), "4821");
    await userEvent.click(screen.getByRole("button", { name: "Save PIN" }));
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(1));
    // while the request is pending: the mutation is configured to be dropped immediately
    expect(queryClient.getMutationCache().getAll()[0].options.gcTime).toBe(0);
    expect(screen.getByLabelText("PIN")).toHaveValue("");
    release();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(0));
    const everything = JSON.stringify([
      queryClient.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]),
      Object.entries(localStorage), Object.entries(sessionStorage), window.location.href,
      spies.map((s) => s.mock.calls),
    ]);
    expect(everything).not.toContain("4821");
    spies.forEach((s) => s.mockRestore());
  });

  it("after a failed save the dialog stays open, the PIN is cleared and no mutation keeps it", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "PUT") throw new ApiError(422, "pin_invalid", "x");
      if (path === "/api/roles") return [];
      return users;
    });
    const { queryClient } = renderAt("/users", routes, PERMS);
    await open();
    await userEvent.type(screen.getByLabelText("PIN"), "4821");
    await userEvent.click(screen.getByRole("button", { name: "Save PIN" }));
    await screen.findByRole("alert");
    // still mounted (so only our own reset can have removed it)
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(JSON.stringify(queryClient.getMutationCache().getAll().map((m) => m.state.variables ?? null))).not.toContain("4821");
    expect(screen.getByLabelText("PIN")).toHaveValue("");
  });
});
