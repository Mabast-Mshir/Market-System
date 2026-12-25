import { expect, test } from "@playwright/test";

const store = {
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: "ar", prices_include_tax: true, timezone: "UTC",
};
const me = {
  id: "u1", username: "clerk", display_name: "Clerk", role: "stock_clerk",
  permissions: ["catalogue.view", "stock.view", "stock.record_waste"], store,
};
const rice = { product_id: "p1", sku: "RICE", name: "أرز", unit_type: "weight", unit: "g", quantity: -500 };

test("stock screen works in RTL and a clerk records waste in kilograms", async ({ page }) => {
  const posted: unknown[] = [];
  await page.route("**/api/auth/me", (r) => r.fulfill({ json: me }));
  await page.route("**/api/stock/expiring/count", (r) => r.fulfill({ json: { count: 0, days: 3 } }));
  await page.route("**/api/stock?*", (r) => r.fulfill({ json: { items: [rice], next_cursor: null } }));
  await page.route("**/api/stock/p1/movements?*", (r) => r.fulfill({ json: { items: [], next_cursor: null } }));
  await page.route("**/api/stock/adjustments", (r) => {
    posted.push(r.request().postDataJSON());
    return r.fulfill({ status: 201, json: {} });
  });
  await page.goto("/stock");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByRole("row", { name: /RICE/ }).locator(".qty--negative")).toBeVisible();
  await page.getByRole("button", { name: "RICE" }).click();
  const dialog = page.getByRole("region", { name: /RICE/ });
  await expect(dialog.getByLabel("النوع").locator("option")).toHaveCount(2);
  await dialog.getByLabel("الكمية (كغ)").fill("1.25");
  await dialog.getByLabel("السبب").fill("سقط");
  await dialog.getByRole("button", { name: "تسجيل التعديل" }).click();
  await expect(dialog.getByRole("status")).toBeVisible();
  expect(posted).toEqual([{
    product_id: "p1", movement_type: "damaged", quantity_delta: -1250, reason: "سقط",
    idempotency_key: expect.stringMatching(/^[0-9a-f-]{36}$/),
  }]);
});
