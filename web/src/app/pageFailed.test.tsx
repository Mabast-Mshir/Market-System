import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/queryClient";
import { initI18n } from "../i18n";
import { STORE } from "../features/products/testUtils";
import { App } from "./App";
import { AuthContext, type AuthValue } from "./auth";

vi.mock("../features/till/TillApp", () => ({ TillApp: () => { throw new Error("secret detail"); } }));
vi.mock("../features/products/ProductListPage", () => ({ ProductListPage: () => { throw new Error("secret detail"); } }));

const value: AuthValue = {
  me: { id: "u", username: "m", display_name: "M", role: "manager", permissions: ["catalogue.view"], store: STORE },
  loading: false, can: (p) => p === "catalogue.view", login: async () => {}, logout: async () => {},
};
afterEach(() => vi.restoreAllMocks());

describe("a page that fails", () => {
  it.each([
    ["/products", "en", "Something went wrong on this page", "Reload"],
    ["/till", "en", "Something went wrong on this page", "Reload"],
    ["/till", "ar", "حدث خطأ في هذه الصفحة", "إعادة التحميل"],
  ])("%s says so in %s, with a way on and no details", async (path, lang, title, reload) => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    await initI18n(lang);
    window.history.pushState({}, "", path);
    render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthContext.Provider value={value}><App /></AuthContext.Provider>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: reload })).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/secret detail|Error|at /);
  });
});
