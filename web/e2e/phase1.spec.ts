// Phase 1 acceptance (spec §12): runs against the real API and database started by
// scripts/e2e.sh, which passes the throwaway passwords in E2E_* environment variables.
// No route is mocked here.
import { expect, test, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";

const fixture = fileURLToPath(new URL("./fixtures/products.csv", import.meta.url));

function secret(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set; run this spec through scripts/e2e.sh`);
  return value;
}

async function login(page: Page, username: string, password: string) {
  await page.goto("/");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
}

const nav = (page: Page, name: string) =>
  page.getByRole("navigation", { name: "Main" }).getByRole("link", { name, exact: true });

// The steps build on each other (users, then products, then prices and stock).
test.describe.configure({ mode: "serial" });

test("admin creates a manager from the Users screen and the manager can log in", async ({ page }) => {
  await login(page, "admin", secret("E2E_ADMIN_PASSWORD"));
  await nav(page, "Users").click();
  await page.getByRole("button", { name: "New user" }).click();
  const form = page.getByRole("form", { name: "New user" });
  await form.getByLabel("Username").fill("manager.ui");
  await form.getByLabel("Display name").fill("Maya Manager");
  await form.getByLabel("Role").selectOption({ label: "Manager" });
  await form.getByLabel("Password").fill(secret("E2E_UI_MANAGER_PASSWORD"));
  await form.getByRole("button", { name: "Create user" }).click();
  await expect(page.getByRole("row", { name: /manager\.ui/ })).toBeVisible();

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  await login(page, "manager.ui", secret("E2E_UI_MANAGER_PASSWORD"));
  await expect(page.getByText("Maya Manager")).toBeVisible();
  await expect(page.getByRole("link", { name: "Import" })).toBeVisible();
});

test("manager imports products: dry run shows 20 rows valid, commit succeeds, list shows them with prices", async ({ page }) => {
  await login(page, "manager", secret("E2E_MANAGER_PASSWORD"));
  await nav(page, "Import").click();
  await page.getByLabel("CSV file").setInputFiles(fixture);

  await expect(page.getByText("The file is valid and ready to import.")).toBeVisible();
  const counts = page.locator(".counts");
  await expect(counts.locator("div", { hasText: "Rows" })).toContainText("20");
  await expect(counts.locator("div", { hasText: "New products" })).toContainText("20");
  // Nothing is written by the dry run.
  await nav(page, "Products").click();
  await expect(page.getByText("No products found")).toBeVisible();

  await nav(page, "Import").click();
  await page.getByLabel("CSV file").setInputFiles(fixture);
  await expect(page.getByText("The file is valid and ready to import.")).toBeVisible();
  await page.getByRole("button", { name: "Import", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Import complete" })).toBeVisible();

  await nav(page, "Products").click();
  await expect(page.locator("tbody tr")).toHaveCount(20);
  await expect(page.getByRole("row", { name: /MILK-1L/ })).toContainText("$1.20");
  // "4,10" (decimal comma, as Excel writes it in many locales) is the same as 4.10.
  await expect(page.getByRole("row", { name: /BTR-200/ })).toContainText("$4.10");
  await expect(page.getByRole("row", { name: /BAN-KG/ })).toContainText("Weight");
});

test("manager schedules a new price now: list shows the new price, history shows both", async ({ page }) => {
  await login(page, "manager", secret("E2E_MANAGER_PASSWORD"));
  await page.getByRole("link", { name: "MILK-1L" }).click();
  await expect(page.getByRole("heading", { name: "MILK-1L" })).toBeVisible();
  const prices = page.getByRole("region", { name: "Price" });
  await expect(prices).toContainText("Current price: $1.20");

  await prices.getByLabel("Amount").fill("1.35");
  await prices.getByRole("button", { name: "Schedule price" }).click();
  await expect(prices).toContainText("Current price: $1.35");
  const history = prices.locator("tbody tr");
  await expect(history).toHaveCount(2);
  await expect(prices.locator("tbody")).toContainText("$1.20");
  await expect(prices.locator("tbody")).toContainText("$1.35");

  await page.getByRole("link", { name: "Back to products" }).click();
  await expect(page.getByRole("row", { name: /MILK-1L/ })).toContainText("$1.35");
});

test("manager records opening balance +24 then damaged -2: stock shows 22", async ({ page }) => {
  await login(page, "manager", secret("E2E_MANAGER_PASSWORD"));
  await nav(page, "Stock").click();
  await page.getByRole("button", { name: "EGG-12" }).click();
  const drawer = page.getByRole("region", { name: /EGG-12/ });

  await drawer.getByLabel("Type").selectOption({ label: "Opening balance" });
  await drawer.getByLabel("Quantity").fill("24");
  await drawer.getByLabel("Reason").fill("Opening count");
  await drawer.getByRole("button", { name: "Record adjustment" }).click();
  await expect(drawer.getByRole("status")).toContainText("Adjustment recorded");
  await expect(page.getByRole("row", { name: /EGG-12/ }).locator(".num").first()).toHaveText("24");

  // damaged goods have a page of their own, which opens with the product
  await drawer.getByRole("link", { name: "Record waste" }).click();
  await page.getByLabel("How many pieces").fill("2");
  await page.getByLabel("Damaged").check();
  await page.getByLabel("Broken").check();
  await page.getByRole("button", { name: "Record", exact: true }).click();
  await expect(page.getByText(/^Recorded as damaged: 2 pieces of/)).toBeVisible();
  await nav(page, "Stock").click();
  await page.getByRole("button", { name: "EGG-12" }).click();
  await expect(page.getByRole("row", { name: /EGG-12/ }).locator(".num").first()).toHaveText("22");
  await expect(drawer.getByRole("row", { name: /Opening balance/ })).toContainText("+24");
  await expect(drawer.getByRole("row", { name: /Damaged/ })).toContainText("-2");
});

test("stock clerk does not see Import and cannot open /import", async ({ page }) => {
  await login(page, "clerk", secret("E2E_CLERK_PASSWORD"));
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: "Stock", exact: true })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Import" })).toHaveCount(0);

  await page.goto("/import");
  await expect(page.getByRole("heading", { name: "Import products" })).toHaveCount(0);
  await expect(page).not.toHaveURL(/\/import$/);

  // The server enforces it too, not just the screen.
  const res = await page.request.post("/api/catalogue/import?dry_run=true", {
    multipart: { file: { name: "products.csv", mimeType: "text/csv", buffer: Buffer.from("sku,name\nX,X\n") } },
  });
  expect(res.status()).toBe(403);
});

test("unknown barcode search finds nothing; UPC form of an imported EAN finds the product", async ({ page }) => {
  await login(page, "manager", secret("E2E_MANAGER_PASSWORD"));
  await nav(page, "Products").click();
  const search = page.getByLabel("Search by SKU, name, brand or barcode");

  await search.fill("5901234123457"); // a valid EAN-13 that no product carries
  await expect(page.getByText("No products found")).toBeVisible();

  // The import stored 0023456789015 (EAN-13); its 12-digit UPC-A form is the same GTIN.
  await search.fill("023456789015");
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await expect(page.getByRole("row", { name: /JUC-OJ1/ })).toContainText("0023456789015");
});
