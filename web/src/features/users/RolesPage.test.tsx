import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Route } from "react-router-dom";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { renderAt } from "../products/testUtils";
import { RolesPage } from "./RolesPage";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));

const PERMS = ["catalogue.view", "roles.manage", "users.manage", "future.thing"];
const roles = () => [
  { code: "admin", name: "Administrator", permissions: ["catalogue.view", "roles.manage", "users.manage"] },
  { code: "cashier", name: "Cashier", permissions: ["catalogue.view"] },
  { code: "manager", name: "Manager", permissions: [] as string[] },
];

beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit & { json?: unknown }) => {
    if (path === "/api/permissions") return PERMS;
    if (path === "/api/roles") return roles();
    if (init?.method === "PUT") return { code: "x", permissions: [] };
    throw new Error(`unexpected ${path}`);
  });
});

const routes = <Route path="/roles" element={<RolesPage />} />;
const puts = () => mocked.mock.calls.filter(([, i]) => (i as RequestInit | undefined)?.method === "PUT");

describe("RolesPage", () => {
  it("renders columns from /api/permissions with i18n labels and the raw code as fallback", async () => {
    renderAt("/roles", routes, PERMS);
    expect(await screen.findByRole("columnheader", { name: "View products" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "future.thing" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "Cashier" })).toBeInTheDocument();
  });

  it("disables the whole admin row and says why (the admin role always has every permission)", async () => {
    renderAt("/roles", routes, PERMS);
    const row = (await screen.findByRole("rowheader", { name: "Administrator" })).closest("tr")!;
    expect(row).toHaveAttribute("title", "The administrator role always has every permission");
    for (const p of ["Manage roles", "Manage users", "View products", "future.thing"]) {
      expect(screen.getByRole("checkbox", { name: `Administrator: ${p}` })).toBeDisabled();
    }
    expect(screen.getByRole("checkbox", { name: "Cashier: Manage roles" })).toBeEnabled();
    expect(screen.getByRole("rowheader", { name: "Cashier" }).closest("tr")).not.toHaveAttribute("title");
  });

  it("lets a 401 reach the central sign-out handler unwrapped", async () => {
    const { setSessionExpiredHandler } = await import("../../api/queryClient");
    const expired = vi.fn();
    const off = setSessionExpiredHandler(expired);
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/permissions") return PERMS;
      if (path === "/api/roles") return roles();
      if (init?.method === "PUT") throw new ApiError(401, "not_authenticated", "Authentication required");
      throw new Error(path);
    });
    try {
      renderAt("/roles", routes, PERMS);
      await userEvent.click(await screen.findByRole("checkbox", { name: "Manager: View products" }));
      await userEvent.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(expired).toHaveBeenCalled());
      expect(await screen.findByRole("alert")).toHaveTextContent("Please sign in to continue");
    } finally {
      off();
    }
  });

  it("keeps Save disabled until something changes, then sends one PUT per changed role", async () => {
    renderAt("/roles", routes, PERMS);
    const save = await screen.findByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "Cashier: Manage users" }));
    expect(save).toBeEnabled();
    await userEvent.click(save);
    await waitFor(() => expect(puts()).toHaveLength(1));
    expect(puts()[0][0]).toBe("/api/roles/cashier/permissions");
    expect((puts()[0][1] as { json: unknown }).json).toEqual({ permissions: ["catalogue.view", "users.manage"] });
  });

  it("does not send a role that was toggled back to its original state", async () => {
    renderAt("/roles", routes, PERMS);
    const cb = await screen.findByRole("checkbox", { name: "Manager: View products" });
    await userEvent.click(cb);
    await userEvent.click(cb);
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("shows a translated error when the API refuses", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/permissions") return PERMS;
      if (path === "/api/roles") return roles();
      if (init?.method === "PUT") throw new ApiError(422, "unknown_permission", "Unknown permission");
      throw new Error(path);
    });
    renderAt("/roles", routes, PERMS);
    await userEvent.click(await screen.findByRole("checkbox", { name: "Manager: View products" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("One of those permissions does not exist");
  });

  it("disables the checkboxes while a save is pending", async () => {
    let release!: () => void;
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/permissions") return PERMS;
      if (path === "/api/roles") return roles();
      if (init?.method === "PUT") await new Promise<void>((r) => (release = r));
      return {};
    });
    renderAt("/roles", routes, PERMS);
    const cb = await screen.findByRole("checkbox", { name: "Manager: View products" });
    await userEvent.click(cb);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(cb).toBeDisabled());
    release();
    await waitFor(() => expect(cb).toBeEnabled());
  });

  it("after a partial failure keeps only the failed role's edits and names it", async () => {
    const server = roles();
    mocked.mockImplementation(async (path: string, init?: { json?: unknown }) => {
      if (path === "/api/permissions") return PERMS;
      if (path === "/api/roles") return structuredClone(server);
      if (path === "/api/roles/cashier/permissions") {
        server.find((r) => r.code === "cashier")!.permissions = (init!.json as { permissions: string[] }).permissions;
        return {};
      }
      if (path === "/api/roles/manager/permissions") throw new ApiError(422, "unknown_permission", "x");
      throw new Error(path);
    });
    renderAt("/roles", routes, PERMS);
    await userEvent.click(await screen.findByRole("checkbox", { name: "Cashier: Manage users" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Manager: View products" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Manager");
    expect(alert).toHaveTextContent("One of those permissions does not exist");
    expect(puts().map(([p]) => p)).toEqual(["/api/roles/cashier/permissions", "/api/roles/manager/permissions"]);
    // roles were re-fetched; cashier now matches the server, manager keeps the unsaved edit
    await waitFor(() => expect(screen.getByText("1 role changed")).toBeInTheDocument());
    expect(screen.getByRole("checkbox", { name: "Cashier: Manage users" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Manager: View products" })).toBeChecked();
    expect(mocked.mock.calls.filter(([p]) => p === "/api/roles" ).length).toBeGreaterThanOrEqual(2);
  });

  it("shows translated role names with the server name as fallback", async () => {
    mocked.mockImplementation(async (path: string) => {
      if (path === "/api/permissions") return PERMS;
      return [...roles(), { code: "auditor", name: "Auditor (custom)", permissions: [] }];
    });
    renderAt("/roles", routes, PERMS);
    expect(await screen.findByRole("rowheader", { name: "Auditor (custom)" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "Administrator" })).toBeInTheDocument();
  });

  it("disables ungrantable permissions and rows of roles that outrank the actor", async () => {
    renderAt("/roles", routes, ["roles.manage", "catalogue.view"]);
    // actor lacks users.manage: cannot grant it; admin outranks the actor: whole row disabled
    expect(await screen.findByRole("checkbox", { name: "Cashier: Manage users" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Cashier: View products" })).toBeEnabled();
    expect(screen.getByRole("checkbox", { name: "Administrator: View products" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Manager: View products" })).toBeEnabled();
  });

  it("clears a saved role's draft only after the roles refetch, so nothing flickers", async () => {
    const server = roles();
    let release!: () => void;
    let gate = false;
    mocked.mockImplementation(async (path: string, init?: RequestInit & { json?: unknown }) => {
      if (path === "/api/permissions") return PERMS;
      if (path === "/api/roles") {
        if (gate) await new Promise<void>((r) => (release = r));
        return structuredClone(server);
      }
      if (init?.method === "PUT") {
        server.find((r) => r.code === "manager")!.permissions = (init.json as { permissions: string[] }).permissions;
        gate = true; // the refetch after saving is held open
        return {};
      }
      throw new Error(path);
    });
    renderAt("/roles", routes, PERMS);
    const cb = await screen.findByRole("checkbox", { name: "Manager: View products" });
    await userEvent.click(cb);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(release).toBeDefined());
    expect(cb).toBeChecked(); // still the edited value while the refetch is in flight
    release();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeDisabled());
    expect(cb).toBeChecked();
  });
});
