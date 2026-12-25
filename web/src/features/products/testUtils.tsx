import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { createMemoryRouter, RouterProvider, Routes } from "react-router-dom";
import { createQueryClient } from "../../api/queryClient";
import { AuthContext, type AuthValue } from "../../app/auth";

export const STORE = {
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: "en", prices_include_tax: true, timezone: "UTC",
};

export function renderAt(
  path: string,
  routes: ReactElement,
  permissions: string[],
  overrides: Partial<AuthValue> = {},
) {
  const value: AuthValue = {
    me: { id: "u1", username: "m", display_name: "Mona", role: "manager", permissions, store: STORE },
    loading: false,
    can: (p) => permissions.includes(p),
    login: async () => {},
    logout: async () => {},
    ...overrides,
  };
  const queryClient = createQueryClient();
  queryClient.setDefaultOptions({ queries: { retry: false } });
  // A data router, as the app has: LeaveGuard needs one.
  const router = createMemoryRouter([{ path: "*", element: <Routes>{routes}</Routes> }], { initialEntries: [path] });
  const result = render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={value}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  );
  return { ...result, queryClient, router };
}

export const product = (over: Record<string, unknown> = {}) => ({
  id: "p1", sku: "MILK1", name: { en: "Milk", ar: "حليب" }, brand: "Dairyco", plu: null, category_id: null,
  unit_type: "each", tax_class_code: "STD", status: "active", barcodes: ["6001234567890"],
  current_price_minor: 1250, ...over,
});
