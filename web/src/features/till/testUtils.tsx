import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { vi } from "vitest";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ApiError, apiFetch } from "../../api/client";
import { createQueryClient } from "../../api/queryClient";
import { TillApp } from "./TillApp";

export const DEVICE = {
  till: { id: "t1", code: "T01", name: "Front till" },
  store: { id: "s1", name: "Main Store", currency_code: "USD", currency_exponent: 2, default_locale: "en" },
};
export const STORE = {
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: "en", prices_include_tax: true, timezone: "UTC",
};
export const SHIFT = {
  id: "sh1", till_id: "t1", user_id: "u1", business_day: "2026-12-21", opened_at: "2026-12-21T08:00:00Z",
  opening_float_minor: 10000, closed_at: null, expected_minor: null, counted_minor: null, variance_minor: null,
};
export type Call = { method: string; path: string; json?: unknown };

/** A tiny fake till server behind the mocked apiFetch. Mutate its fields to steer a test. */
export class FakeServer {
  calls: Call[] = [];
  signedIn = false;
  notATill = false;
  shift: Record<string, unknown> | null = null;
  denominations: number[] = [100, 25];
  idleMinutes = 5;
  tenders: unknown[] = [];
  exponent = 2;
  permissions = ["till.sell"];
  /** The checkout settings' loyalty fields: 100 points are worth 1.00. */
  loyalty = { loyalty_enabled: true, redeem_points: 100, redeem_value_minor: 100, min_redeem_points: 0 };
  /** The checkout settings' gift card and store credit fields. */
  storedValue = { gift_card_min_load_minor: 100, gift_card_max_balance_minor: 100000, gift_card_reload: true, store_credit_refunds: "no_receipt" };
  /** Extra handlers run first; return undefined to fall through. */
  hook: (c: Call) => unknown | Promise<unknown> = () => undefined;
  closeResult: Record<string, unknown> = { ...SHIFT, closed_at: "2026-12-21T16:00:00Z", expected_minor: 12345, counted_minor: 12000, variance_minor: -345 };

  me() {
    return {
      id: "u1", username: "mona", display_name: "Mona", role: "cashier",
      permissions: this.permissions, store: { ...STORE, currency_exponent: this.exponent },
      till: DEVICE.till,
    };
  }

  attach(mocked: ReturnType<typeof vi.mocked<typeof apiFetch>>) {
    mocked.mockReset();
    mocked.mockImplementation(async (path: string, init?: RequestInit & { json?: unknown }) => {
      const c: Call = { method: init?.method ?? "GET", path, json: init?.json };
      this.calls.push(c);
      const hooked = await this.hook(c);
      if (hooked !== undefined) return hooked;
      const key = `${c.method} ${path}`;
      switch (key) {
        case "GET /api/till/device":
          if (this.notATill) throw new ApiError(404, "not_a_till", "Not a till");
          return { ...DEVICE, store: { ...DEVICE.store, currency_exponent: this.exponent } };
        case "GET /api/auth/me":
          if (!this.signedIn) throw new ApiError(401, "not_authenticated", "Authentication required");
          return this.me();
        case "POST /api/till/login": {
          const body = c.json as { username: string; pin: string };
          if (body.pin !== "1234") throw new ApiError(401, "invalid_credentials", "Invalid username or PIN");
          this.signedIn = true;
          // the login response lists the role's FULL permissions; the till must ignore it
          return { ...this.me(), permissions: ["till.sell", "users.manage", "catalogue.edit"] };
        }
        case "GET /api/settings/checkout":
          return {
            denominations: this.denominations, till_idle_lock_minutes: this.idleMinutes, blind_close: true,
            tenders: this.tenders, cash_rounding_minor: 5, price_override_max_bp: 1000, refund_limit_minor: null,
            receipt_header: {}, scale_layouts: [], tax_rounding: "half_up", ...this.loyalty, ...this.storedValue,
          };
        case "GET /api/shifts/current":
          return this.shift;
        case "POST /api/auth/logout":
          this.signedIn = false;
          return undefined;
        case "POST /api/shifts/open":
          this.shift = { ...SHIFT };
          return this.shift;
        case "POST /api/shifts/current/close":
          return this.closeResult;
        case "POST /api/shifts/current/cash-movements":
          return { id: "m1" };
      }
      throw new Error(`unexpected ${key}`);
    });
  }

  posts(path: string) {
    return this.calls.filter((c) => c.method === "POST" && c.path === path);
  }
}

export function renderTill(path = "/till") {
  const queryClient = createQueryClient();
  queryClient.setDefaultOptions({ queries: { retry: false } });
  const result = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/till/*" element={<TillApp />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, queryClient };
}
