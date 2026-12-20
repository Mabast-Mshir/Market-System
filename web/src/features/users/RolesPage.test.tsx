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
    renderAt("/roles", routes, ["roles.manage"]);
    expect(await screen.findByRole("columnheader", { name: "View products" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "future.thing" })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "Cashier" })).toBeInTheDocument();
  });

  it("disables users.manage and roles.manage on admin only", async () => {
    renderAt("/roles", routes, ["roles.manage"]);
    const cb = await screen.findByRole("checkbox", { name: "Administrator: Manage roles" });
    expect(cb).toBeDisabled();
    expect(cb).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Administrator: Manage users" })).toBeDisabled();
    expect(screen.getByRole("checkbox", { name: "Administrator: View products" })).toBeEnabled();
    expect(screen.getByRole("checkbox", { name: "Cashier: Manage roles" })).toBeEnabled();
  });

  it("keeps Save disabled until something changes, then sends one PUT per changed role", async () => {
    renderAt("/roles", routes, ["roles.manage"]);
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
    renderAt("/roles", routes, ["roles.manage"]);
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
    renderAt("/roles", routes, ["roles.manage"]);
    await userEvent.click(await screen.findByRole("checkbox", { name: "Manager: View products" }));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("One of those permissions does not exist");
  });
});
