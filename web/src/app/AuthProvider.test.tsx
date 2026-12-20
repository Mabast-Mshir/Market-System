import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import i18next from "i18next";
import { initI18n } from "../i18n";
import { AuthProvider } from "./AuthProvider";
import { useAuth } from "./auth";

const meBody = {
  id: "u1", username: "admin", display_name: "Admin", role: "owner", permissions: ["users.manage"],
  store: {
    id: "s1", code: "MAIN", name: "Main", currency_code: "IQD", currency_exponent: 0,
    default_locale: "ar", prices_include_tax: true, timezone: "Asia/Baghdad",
  },
};

function json(status: number, body: unknown) {
  return new Response(body === undefined ? null : JSON.stringify(body), { status });
}

function Probe() {
  const { me, loading, can, login, logout } = useAuth();
  if (loading) return <p>loading</p>;
  return (
    <div>
      <p>{me ? `hello ${me.display_name}` : "anonymous"}</p>
      <p>{can("users.manage") ? "can-manage" : "cannot-manage"}</p>
      <button onClick={() => login("admin", "pw")}>login</button>
      <button onClick={() => logout()}>logout</button>
    </div>
  );
}

function setup() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <AuthProvider><Probe /></AuthProvider>
    </QueryClientProvider>,
  );
  return qc;
}

beforeAll(() => initI18n("en"));
afterEach(() => {
  vi.unstubAllGlobals();
  applyReset();
});
function applyReset() {
  document.documentElement.removeAttribute("dir");
}

describe("AuthProvider", () => {
  it("treats a 401 from /me as signed out", async () => {
    vi.stubGlobal("fetch", vi.fn(async () =>
      json(401, { error: { code: "unauthenticated", message: "no", details: null } })));
    setup();
    expect(await screen.findByText("anonymous")).toBeInTheDocument();
    expect(screen.getByText("cannot-manage")).toBeInTheDocument();
  });

  it("applies the store locale and direction after login", async () => {
    const fetchMock = vi.fn(async (url: string) =>
      url.endsWith("/me")
        ? json(401, { error: { code: "unauthenticated", message: "no", details: null } })
        : json(200, meBody));
    vi.stubGlobal("fetch", fetchMock);
    setup();
    await userEvent.click(await screen.findByText("login"));
    expect(await screen.findByText("hello Admin")).toBeInTheDocument();
    expect(screen.getByText("can-manage")).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("rtl");
    expect(i18next.language).toBe("ar");
  });

  it("logout clears the query cache and signs out", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) =>
      init?.method === "POST" && url.endsWith("/logout") ? json(204, undefined) : json(200, meBody));
    vi.stubGlobal("fetch", fetchMock);
    const qc = setup();
    expect(await screen.findByText("hello Admin")).toBeInTheDocument();
    qc.setQueryData(["products"], [1, 2, 3]);
    await userEvent.click(screen.getByText("logout"));
    await waitFor(() => expect(screen.getByText("anonymous")).toBeInTheDocument());
    expect(qc.getQueryData(["products"])).toBeUndefined();
  });
});
