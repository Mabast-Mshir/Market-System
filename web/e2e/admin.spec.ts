import { expect, test } from "@playwright/test";

const store = {
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: "ar", prices_include_tax: true, timezone: "UTC",
};
const me = {
  id: "u1", username: "admin", display_name: "Admin", role: "admin",
  permissions: ["users.manage", "roles.manage", "settings.manage", "stock.view"], store,
};
const job = (name: string, over = {}) => ({
  name, last_run_at: null, last_ok_at: "2026-12-20T02:30:00Z", last_ok: true, stale: false, detail: null, ...over,
});

test("users, roles matrix and the backup banner work in RTL", async ({ page }) => {
  const puts: unknown[] = [];
  await page.route("**/api/auth/me", (r) => r.fulfill({ json: me }));
  await page.route("**/api/stock/expiring/count", (r) => r.fulfill({ json: { count: 0, days: 3 } }));
  await page.route("**/api/ops/status", (r) =>
    r.fulfill({ json: { jobs: [job("backup", { stale: true }), job("partitions")] } }),
  );
  await page.route("**/api/users", (r) =>
    r.fulfill({
      json: [
        { id: "u2", username: "sam", display_name: "سام", role: "cashier", is_active: true, locked: true },
      ],
    }),
  );
  await page.route("**/api/permissions", (r) => r.fulfill({ json: ["roles.manage", "stock.view", "users.manage"] }));
  await page.route("**/api/roles", (r) =>
    r.fulfill({
      json: [
        { code: "admin", name: "Administrator", permissions: ["roles.manage", "stock.view", "users.manage"] },
        { code: "cashier", name: "Cashier", permissions: [] },
      ],
    }),
  );
  await page.route("**/api/roles/cashier/permissions", (r) => {
    puts.push(r.request().postDataJSON());
    return r.fulfill({ json: { code: "cashier", permissions: ["stock.view"] } });
  });

  await page.goto("/users");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByRole("status").filter({ hasText: "36" })).toBeVisible();
  await expect(page.getByRole("row", { name: /sam/ }).locator(".badge--warn")).toBeVisible();

  await page.getByRole("link", { name: "الأدوار" }).click();
  await expect(page.getByRole("checkbox", { name: /مسؤول النظام.*إدارة الأدوار/ })).toBeDisabled();
  await page.getByRole("checkbox", { name: /كاشير.*عرض المخزون/ }).check();
  await page.getByRole("button", { name: "حفظ" }).click();
  await expect.poll(() => puts).toEqual([{ permissions: ["stock.view"] }]);
});
