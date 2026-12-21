import { act, renderHook, screen, waitFor, within } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { createQueryClient } from "../../api/queryClient";
import { initI18n } from "../../i18n";
import { FakeServer, renderTill, SHIFT } from "./testUtils";
import { useTillSessionState } from "./useTillSession";

vi.mock("../../api/client", async (orig) => ({ ...(await orig<object>()), apiFetch: vi.fn() }));
import { apiFetch } from "../../api/client";
const mocked = vi.mocked(apiFetch);

beforeAll(() => initI18n("en"));
let server: FakeServer;
beforeEach(() => {
  server = new FakeServer();
  server.attach(mocked);
});
afterEach(() => vi.useRealTimers());

const pinField = () => screen.getByLabelText("PIN");

async function signIn(user = userEvent) {
  await user.type(await screen.findByLabelText("Username"), "mona");
  await user.type(pinField(), "1234");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("TillApp", () => {
  it("shows not-a-till screen on 404", async () => {
    server.notATill = true;
    renderTill();
    expect(await screen.findByText("This computer is not registered as a till")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the back office" })).toHaveAttribute("href", "/");
    expect(screen.queryByLabelText("Username")).toBeNull();
  });

  it("signs in, takes the permissions from /me and shows the header", async () => {
    server.shift = { ...SHIFT };
    renderTill();
    await signIn();
    expect(await screen.findByText("Mona")).toBeInTheDocument();
    expect(server.posts("/api/till/login")[0].json).toEqual({ username: "mona", pin: "1234" });
    expect(server.calls.filter((c) => c.path === "/api/auth/me").length).toBeGreaterThan(1);
    const code = screen.getByText("T01");
    expect(code).toHaveAttribute("dir", "ltr");
    expect(screen.getByTestId("till-clock")).toHaveAttribute("dir", "ltr");
    expect(screen.getByRole("img", { name: "Online" })).toBeInTheDocument();
  });

  it("restores a signed-in till session on load", async () => {
    server.signedIn = true;
    server.shift = { ...SHIFT };
    renderTill();
    expect(await screen.findByText("Mona")).toBeInTheDocument();
    expect(screen.queryByLabelText("Username")).toBeNull();
  });

  it("a wrong PIN shows a translated error and clears the PIN", async () => {
    renderTill();
    await userEvent.type(await screen.findByLabelText("Username"), "mona");
    await userEvent.type(pinField(), "9999");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid username or password");
    expect(pinField()).toHaveValue("");
  });

  it("locks after idle minutes and unlocks with PIN only", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.signedIn = true;
    server.shift = { ...SHIFT };
    server.idleMinutes = 2;
    renderTill();
    await screen.findByText("Mona");
    await waitFor(() => expect(server.calls.some((c) => c.path === "/api/settings/checkout")).toBe(true));
    await act(async () => { await vi.advanceTimersByTimeAsync(50); });
    // activity inside the window restarts it
    act(() => { vi.advanceTimersByTime(90_000); });
    act(() => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "a", bubbles: true })); });
    act(() => { vi.advanceTimersByTime(90_000); });
    expect(screen.queryByRole("dialog", { name: "Locked" })).toBeNull();
    act(() => { vi.advanceTimersByTime(31_000); });
    const lock = screen.getByRole("dialog", { name: "Locked" });
    vi.useRealTimers();
    expect(within(lock).queryByLabelText("Username")).toBeNull();
    expect(within(lock).getByText(/mona/)).toBeInTheDocument();
    await userEvent.type(within(lock).getByLabelText("PIN"), "1234");
    await userEvent.click(within(lock).getByRole("button", { name: "Unlock" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Locked" })).toBeNull());
    expect(server.posts("/api/till/login").at(-1)!.json).toEqual({ username: "mona", pin: "1234" });
  });

  it("401 shows lock screen keeping username", async () => {
    server.signedIn = true;
    server.shift = { ...SHIFT };
    renderTill();
    await screen.findByText("Mona");
    await userEvent.click(await screen.findByRole("button", { name: "Cash movement" }));
    server.hook = (c) => {
      if (c.path === "/api/shifts/current/cash-movements") throw new ApiError(401, "not_authenticated", "Authentication required");
      return undefined;
    };
    const dlg = screen.getByRole("dialog", { name: "Cash movement" });
    await userEvent.type(within(dlg).getByLabelText("Amount"), "5.00");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "float top-up");
    await userEvent.click(within(dlg).getByRole("button", { name: "Record" }));
    const lock = await screen.findByRole("dialog", { name: "Locked" });
    expect(within(lock).queryByLabelText("Username")).toBeNull();
    expect(within(lock).getByText(/mona/)).toBeInTheDocument();
    // the PIN is the only thing asked; unlocking continues where the cashier was
    await userEvent.type(within(lock).getByLabelText("PIN"), "1234");
    await userEvent.click(within(lock).getByRole("button", { name: "Unlock" }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Locked" })).toBeNull());
    expect(screen.getByRole("dialog", { name: "Cash movement" })).toBeInTheDocument();
    expect(within(screen.getByRole("dialog", { name: "Cash movement" })).getByLabelText("Reason")).toHaveValue("float top-up");
    // and the retried call now works
    server.hook = () => undefined;
    await userEvent.click(within(screen.getByRole("dialog", { name: "Cash movement" })).getByRole("button", { name: "Record" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(server.posts("/api/shifts/current/cash-movements")).toHaveLength(2);
  });

  it("Switch user clears the username", async () => {
    server.signedIn = true;
    server.shift = { ...SHIFT };
    renderTill();
    await screen.findByText("Mona");
    await userEvent.click(await screen.findByRole("button", { name: "Cash movement" }));
    const dlg = screen.getByRole("dialog", { name: "Cash movement" });
    server.hook = (c) => {
      if (c.path === "/api/shifts/current/cash-movements") throw new ApiError(401, "not_authenticated", "x");
      return undefined;
    };
    await userEvent.type(within(dlg).getByLabelText("Amount"), "1");
    await userEvent.type(within(dlg).getByLabelText("Reason"), "x");
    await userEvent.click(within(dlg).getByRole("button", { name: "Record" }));
    const lock = await screen.findByRole("dialog", { name: "Locked" });
    await userEvent.click(within(lock).getByRole("button", { name: "Switch user" }));
    expect(await screen.findByLabelText("Username")).toHaveValue("");
    expect(screen.queryByRole("dialog", { name: "Locked" })).toBeNull();
  });

  it("the PIN field of sign-in and lock screen is a numeric, non-autocompleting password field with a keypad", async () => {
    renderTill();
    await screen.findByLabelText("Username");
    const pin = pinField();
    expect(pin).toHaveAttribute("type", "password");
    expect(pin).toHaveAttribute("inputmode", "numeric");
    expect(pin).toHaveAttribute("autocomplete", "off");
    await userEvent.click(screen.getByRole("button", { name: "Digit 4" }));
    await userEvent.click(screen.getByRole("button", { name: "Digit 2" }));
    expect(pin).toHaveValue("42");
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(pin).toHaveValue("4");
  });

  it("the PIN never reaches a cache, storage, the URL or the console, and is cleared after sign-in", async () => {
    const spies = (["log", "info", "warn", "error", "debug"] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}));
    server.shift = { ...SHIFT };
    const { queryClient } = renderTill();
    await signIn();
    await screen.findByText("Mona");
    await waitFor(() => expect(queryClient.getMutationCache().getAll()).toHaveLength(0));
    const everything = JSON.stringify([
      queryClient.getQueryCache().getAll().map((q) => [q.queryKey, q.state.data]),
      Object.entries(localStorage), Object.entries(sessionStorage), window.location.href,
      spies.map((s) => s.mock.calls),
    ]);
    expect(everything).not.toContain("1234");
    spies.forEach((s) => s.mockRestore());
  });

  it("failed sign-in leaves no mutation holding the PIN and uses gcTime 0", async () => {
    const { queryClient } = renderTill();
    await userEvent.type(await screen.findByLabelText("Username"), "mona");
    await userEvent.type(pinField(), "9999");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByRole("alert");
    const ms = queryClient.getMutationCache().getAll();
    expect(JSON.stringify(ms.map((m) => m.state.variables ?? null))).not.toContain("9999");
    ms.forEach((m) => expect(m.options.gcTime).toBe(0));
  });
});

describe("useTillSessionState", () => {
  it("takes permissions from /me only, never from the login response", async () => {
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={createQueryClient()}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useTillSessionState(true), { wrapper });
    await waitFor(() => expect(result.current.restoring).toBe(false));
    await act(async () => { await result.current.login("mona", "1234"); });
    expect(result.current.permissions).toEqual(["till.sell"]);
    expect(result.current.can("users.manage")).toBe(false);
    expect(result.current.can("till.sell")).toBe(true);
    expect(result.current.user?.display_name).toBe("Mona");
    expect(result.current.locked).toBe(false);
  });
});
