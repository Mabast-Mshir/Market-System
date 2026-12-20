import { expect, test } from "@playwright/test";

const store = {
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: "ar", prices_include_tax: true, timezone: "UTC",
};
const me = {
  id: "u1", username: "admin", display_name: "Admin", role: "owner",
  permissions: ["catalogue.view", "catalogue.edit", "prices.edit"], store,
};
const milk = {
  id: "p1", sku: "MILK1", name: { ar: "حليب كامل الدسم", en: "Milk" }, brand: "Dairyco", category_id: null,
  unit_type: "each", tax_class_code: "STD", status: "active", barcodes: ["6001234567890"], current_price_minor: 1250,
};

test("products list and detail work in Arabic/RTL, and a price can be scheduled", async ({ page }) => {
  const posted: unknown[] = [];
  await page.route("**/api/auth/me", (r) => r.fulfill({ json: me }));
  await page.route("**/api/products?*", (r) => r.fulfill({ json: { items: [milk], next_cursor: null } }));
  await page.route("**/api/products/p1", (r) => r.fulfill({ json: milk }));
  await page.route("**/api/categories", (r) => r.fulfill({ json: [] }));
  await page.route("**/api/tax-classes", (r) => r.fulfill({ json: [{ code: "STD", name: "Standard" }] }));
  await page.route("**/api/products/p1/prices", (r) => {
    if (r.request().method() === "POST") {
      posted.push(r.request().postDataJSON());
      return r.fulfill({
        status: 422,
        json: { error: { code: "invalid_amount", message: "bad", details: null } },
      });
    }
    return r.fulfill({ json: { current: null, history: [] } });
  });

  await page.goto("/products");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  const row = page.getByRole("row", { name: /MILK1/ });
  await expect(row.getByText("حليب كامل الدسم")).toHaveAttribute("dir", "auto");
  await expect(row).toContainText("12");
  await row.getByRole("link", { name: "MILK1" }).click();

  await expect(page.getByRole("heading", { name: "MILK1" })).toBeVisible();
  await page.getByLabel("المبلغ").fill("12.505");
  await page.getByRole("button", { name: "جدولة السعر" }).click();
  await expect(page.getByRole("alert")).toContainText("أدخل سعراً");
  expect(posted).toEqual([{ amount: "12.505", effective_from: null, effective_to: null }]);
});
