import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { AuthContext, type AuthValue } from "../../app/auth";
import { ApiError } from "../../api/client";
import { initI18n } from "../../i18n";
import { LoginPage } from "./LoginPage";

beforeAll(() => initI18n("en"));

function setup(login: AuthValue["login"]) {
  const value: AuthValue = { me: null, loading: false, can: () => false, login, logout: vi.fn() };
  render(<AuthContext.Provider value={value}><LoginPage /></AuthContext.Provider>);
}

describe("LoginPage", () => {
  it("has labelled fields and submits the credentials", async () => {
    const login = vi.fn(async () => {});
    setup(login);
    await userEvent.type(screen.getByLabelText("Username"), "admin");
    await userEvent.type(screen.getByLabelText("Password"), "s3cret");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(login).toHaveBeenCalledWith("admin", "s3cret");
  });

  it("announces a failed login in an alert region without echoing the password", async () => {
    const login = vi.fn(async () => {
      throw new ApiError(401, "invalid_credentials", "Invalid username or password", null);
    });
    setup(login);
    await userEvent.type(screen.getByLabelText("Username"), "admin");
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Invalid username or password");
    expect(screen.getByLabelText("Username")).toHaveAttribute("aria-invalid", "true");
    expect(document.body.textContent).not.toContain("wrong");
  });
});
