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

const users = () => [
  { id: "u1", username: "mona", display_name: "Mona", role: "manager", is_active: true, locked: false },
  { id: "u2", username: "sam", display_name: "Sam", role: "cashier", is_active: true, locked: true },
  { id: "u3", username: "old", display_name: "Old", role: "cashier", is_active: false, locked: false },
];
const roles = [
  { code: "admin", name: "Administrator", permissions: [] },
  { code: "cashier", name: "Cashier", permissions: [] },
  { code: "manager", name: "Manager", permissions: [] },
];

type Call = [string, (RequestInit & { json?: unknown }) | undefined];
const writes = () => (mocked.mock.calls as Call[]).filter(([, i]) => i?.method && i.method !== "GET");

beforeEach(() => {
  mocked.mockReset();
  mocked.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === "/api/users" && !init?.method) return users();
    if (path === "/api/roles") return roles;
    if (path === "/api/users" && init?.method === "POST") return { ...users()[0], id: "u9" };
    if (path.endsWith("/password")) return undefined;
    if (init?.method === "PATCH") return users()[0];
    throw new Error(`unexpected ${path}`);
  });
});

const routes = <Route path="/users" element={<UsersPage />} />;
const PERMS = ["users.manage", "roles.manage"];

describe("UsersPage", () => {
  it("lists users and badges the locked ones", async () => {
    renderAt("/users", routes, PERMS);
    const row = (await screen.findByText("sam")).closest("tr")!;
    expect(within(row).getByText("Locked")).toBeInTheDocument();
    expect(within(screen.getByText("mona").closest("tr")!).queryByText("Locked")).toBeNull();
    expect(within(screen.getByText("old").closest("tr")!).getByText("Inactive")).toBeInTheDocument();
  });

  it("unlocks a locked user with PATCH {unlock: true}", async () => {
    renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Unlock sam" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][0]).toBe("/api/users/u2");
    expect(writes()[0][1]!.json).toEqual({ unlock: true });
    expect(screen.queryByRole("button", { name: "Unlock mona" })).toBeNull();
  });

  it("edits only the changed fields; Save is disabled when unchanged", async () => {
    renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Edit mona" }));
    const form = screen.getByRole("form", { name: "Edit mona" });
    const save = within(form).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.selectOptions(within(form).getByLabelText("Role"), "cashier");
    await userEvent.click(within(form).getByLabelText("Active"));
    expect(save).toBeEnabled();
    await userEvent.click(save);
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][1]!.json).toEqual({ role_code: "cashier", is_active: false });
  });

  it("a refetch with another admin's change neither enables Save nor gets reverted", async () => {
    let server = users();
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return structuredClone(server);
      if (path === "/api/roles") return roles;
      if (init?.method === "PATCH") return server[0];
      throw new Error(`unexpected ${path}`);
    });
    const { queryClient } = renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Edit mona" }));
    const panel = screen.getByRole("form", { name: "Edit mona" });
    const save = within(panel).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    // another admin renames mona and makes her a cashier; our list refetches
    server = server.map((u) => (u.id === "u1" ? { ...u, display_name: "Mona K", role: "cashier" } : u));
    await queryClient.invalidateQueries({ queryKey: ["users"] });
    await screen.findByText("Mona K");
    expect(save).toBeDisabled();
    // changing only "active" sends only that, not our stale name and role
    await userEvent.click(within(panel).getByLabelText("Active"));
    await userEvent.click(save);
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0]).toEqual(["/api/users/u1", { method: "PATCH", json: { is_active: false } }]);
  });

  it("shows a translated error such as cannot_deactivate_self", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return users();
      if (path === "/api/roles") return roles;
      throw new ApiError(422, "cannot_deactivate_self", "x");
    });
    renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Edit mona" }));
    const form = screen.getByRole("form", { name: "Edit mona" });
    await userEvent.click(within(form).getByLabelText("Active"));
    await userEvent.click(within(form).getByRole("button", { name: "Save" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("You cannot deactivate your own account");
  });

  it("creates a user with a masked, non-autofilled password that is cleared afterwards", async () => {
    renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "New user" }));
    const form = screen.getByRole("form", { name: "New user" });
    const pw = within(form).getByLabelText("Password");
    expect(pw).toHaveAttribute("type", "password");
    expect(pw).toHaveAttribute("autocomplete", "new-password");
    await userEvent.type(within(form).getByLabelText("Username"), "newbie");
    await userEvent.type(within(form).getByLabelText("Display name"), "New Bie");
    await userEvent.selectOptions(within(form).getByLabelText("Role"), "cashier");
    await userEvent.type(pw, "correct horse 42");
    await userEvent.click(within(form).getByRole("button", { name: "Create user" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][1]!.json).toEqual({
      username: "newbie", display_name: "New Bie", password: "correct horse 42", role_code: "cashier",
    });
    await waitFor(() => expect(screen.queryByRole("form", { name: "New user" })).toBeNull());
  });

  it("clears the password after a failed create and shows weak_password", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return users();
      if (path === "/api/roles") return roles;
      throw new ApiError(422, "weak_password", "x");
    });
    renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "New user" }));
    const form = screen.getByRole("form", { name: "New user" });
    await userEvent.type(within(form).getByLabelText("Username"), "newbie");
    await userEvent.type(within(form).getByLabelText("Display name"), "N");
    await userEvent.type(within(form).getByLabelText("Password"), "short");
    await userEvent.click(within(form).getByRole("button", { name: "Create user" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("10 to 256 characters");
    expect(within(form).getByLabelText("Password")).toHaveValue("");
    expect(within(form).getByLabelText("Username")).toHaveValue("newbie");
  });

  it("resets a password with a masked field and clears it after submitting", async () => {
    renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Edit sam" }));
    const form = screen.getByRole("form", { name: "Reset password for sam" });
    const pw = within(form).getByLabelText("New password");
    expect(pw).toHaveAttribute("type", "password");
    expect(pw).toHaveAttribute("autocomplete", "new-password");
    const submit = within(form).getByRole("button", { name: "Reset password" });
    expect(submit).toBeDisabled();
    await userEvent.type(pw, "another long one 9");
    await userEvent.click(submit);
    await waitFor(() => expect(writes()).toHaveLength(1));
    expect(writes()[0][0]).toBe("/api/users/u2/password");
    expect(writes()[0][1]!.json).toEqual({ new_password: "another long one 9" });
    await waitFor(() => expect(pw).toHaveValue(""));
    expect(await within(form).findByRole("status")).toHaveTextContent("Password reset");
  });

  const passwordsInCache = (qc: { getMutationCache: () => { getAll: () => { state: { variables?: unknown } }[] } }, pw: string) =>
    qc.getMutationCache().getAll().filter((m) => JSON.stringify(m.state.variables ?? null).includes(pw));

  it("keeps no password in the mutation cache after create (success) or reset", async () => {
    const { queryClient } = renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "New user" }));
    const form = screen.getByRole("form", { name: "New user" });
    await userEvent.type(within(form).getByLabelText("Username"), "newbie");
    await userEvent.type(within(form).getByLabelText("Display name"), "N");
    await userEvent.type(within(form).getByLabelText("Password"), "secret-create-123");
    await userEvent.click(within(form).getByRole("button", { name: "Create user" }));
    await waitFor(() => expect(writes()).toHaveLength(1));
    await waitFor(() => expect(passwordsInCache(queryClient, "secret-create-123")).toHaveLength(0));

    await userEvent.click(screen.getByRole("button", { name: "Edit sam" }));
    const reset = screen.getByRole("form", { name: "Reset password for sam" });
    await userEvent.type(within(reset).getByLabelText("New password"), "secret-reset-456");
    await userEvent.click(within(reset).getByRole("button", { name: "Reset password" }));
    await waitFor(() => expect(writes()).toHaveLength(2));
    await waitFor(() => expect(passwordsInCache(queryClient, "secret-reset-456")).toHaveLength(0));
  });

  it("keeps no password in the mutation cache after a failed create or reset", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return users();
      if (path === "/api/roles") return roles;
      throw new ApiError(422, "weak_password", "x");
    });
    const { queryClient } = renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "New user" }));
    const form = screen.getByRole("form", { name: "New user" });
    await userEvent.type(within(form).getByLabelText("Username"), "newbie");
    await userEvent.type(within(form).getByLabelText("Display name"), "N");
    await userEvent.type(within(form).getByLabelText("Password"), "secret-fail-789");
    await userEvent.click(within(form).getByRole("button", { name: "Create user" }));
    await within(form).findByRole("alert");
    await waitFor(() => expect(passwordsInCache(queryClient, "secret-fail-789")).toHaveLength(0));

    await userEvent.click(screen.getByRole("button", { name: "Edit sam" }));
    const reset = screen.getByRole("form", { name: "Reset password for sam" });
    await userEvent.type(within(reset).getByLabelText("New password"), "secret-fail-000");
    await userEvent.click(within(reset).getByRole("button", { name: "Reset password" }));
    await within(reset).findByRole("alert");
    await waitFor(() => expect(passwordsInCache(queryClient, "secret-fail-000")).toHaveLength(0));
  });

  it("signs out locally after resetting your own password (the API revoked every session)", async () => {
    const logout = vi.fn(async () => {});
    renderAt("/users", routes, PERMS, { logout });
    await userEvent.click(await screen.findByRole("button", { name: "Edit mona" })); // mona is u1, the signed-in user
    const reset = screen.getByRole("form", { name: "Reset password for mona" });
    await userEvent.type(within(reset).getByLabelText("New password"), "my own new password");
    await userEvent.click(within(reset).getByRole("button", { name: "Reset password" }));
    await waitFor(() => expect(logout).toHaveBeenCalledTimes(1));
    expect(within(reset).queryByRole("status")).toBeNull();
  });

  it("does not sign out after resetting someone else's password", async () => {
    const logout = vi.fn(async () => {});
    renderAt("/users", routes, PERMS, { logout });
    await userEvent.click(await screen.findByRole("button", { name: "Edit sam" }));
    const reset = screen.getByRole("form", { name: "Reset password for sam" });
    await userEvent.type(within(reset).getByLabelText("New password"), "another long one 9");
    await userEvent.click(within(reset).getByRole("button", { name: "Reset password" }));
    expect(await within(reset).findByRole("status")).toBeInTheDocument();
    expect(logout).not.toHaveBeenCalled();
  });

  it("shows translated role names, falling back to the server name", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return users();
      if (path === "/api/roles") return [...roles, { code: "auditor", name: "Auditor (custom)", permissions: [] }];
      throw new Error(path);
    });
    renderAt("/users", routes, PERMS);
    await userEvent.click(await screen.findByRole("button", { name: "Edit mona" }));
    const options = within(screen.getByRole("form", { name: "Edit mona" }).querySelector("select")!).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["Administrator", "Cashier", "Manager", "Auditor (custom)"]);
  });

  it("keeps Edit and Unlock enabled when the signed-in user holds every permission of the target role", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return users();
      if (path === "/api/roles")
        return [
          { code: "manager", name: "Manager", permissions: ["users.manage", "catalogue.view"] },
          { code: "cashier", name: "Cashier", permissions: ["catalogue.view"] },
        ];
      throw new Error(path);
    });
    renderAt("/users", routes, ["users.manage", "catalogue.view"]);
    expect(await screen.findByRole("button", { name: "Edit sam" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Unlock sam" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Edit mona" })).toBeEnabled(); // manager: subset of own
  });

  it("disables Edit and Unlock for a higher-ranked account", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return users();
      if (path === "/api/roles")
        return [
          { code: "manager", name: "Manager", permissions: ["users.manage", "stock.adjust"] },
          { code: "cashier", name: "Cashier", permissions: [] },
        ];
      throw new Error(path);
    });
    renderAt("/users", routes, ["users.manage"]);
    expect(await screen.findByRole("button", { name: "Edit mona" })).toBeDisabled(); // needs stock.adjust
    expect(screen.getByRole("button", { name: "Edit sam" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Unlock sam" })).toBeEnabled();
  });

  it("disables Unlock for a locked account whose role outranks the signed-in user", async () => {
    mocked.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/api/users" && !init?.method) return users();
      if (path === "/api/roles")
        return [
          { code: "manager", name: "Manager", permissions: ["users.manage"] },
          { code: "cashier", name: "Cashier", permissions: ["stock.adjust"] }, // sam (locked) is a cashier
        ];
      throw new Error(path);
    });
    renderAt("/users", routes, ["users.manage"]);
    expect(await screen.findByRole("button", { name: "Unlock sam" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Edit sam" })).toBeDisabled();
  });
});
