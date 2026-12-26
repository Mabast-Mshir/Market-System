import { expect, test, type Page } from "@playwright/test";

const store = (locale: string) => ({
  id: "s1", code: "MAIN", name: "Main Store", currency_code: "USD", currency_exponent: 2,
  default_locale: locale, prices_include_tax: true, timezone: "UTC",
});
const me = (locale: string) => ({
  id: "u1", username: "admin", display_name: "Admin", role: "owner",
  permissions: ["catalogue.view", "stock.view", "users.manage"], store: store(locale),
});

/** Mocks /api so this smoke test needs no back end (Task 19 runs against the real stack). */
async function mockApi(page: Page, locale: string) {
  let signedIn = false;
  await page.route("**/api/auth/me", (route) =>
    signedIn
      ? route.fulfill({ json: me(locale) })
      : route.fulfill({ status: 401, json: { error: { code: "not_authenticated", message: "Not signed in", details: null } } }),
  );
  await page.route("**/api/auth/login", async (route) => {
    const body = route.request().postDataJSON();
    if (body.password === "right") {
      signedIn = true;
      await route.fulfill({ json: me(locale) });
    } else {
      await route.fulfill({
        status: 401,
        json: { error: { code: "invalid_credentials", message: "Invalid username or password", details: null } },
      });
    }
  });
  await page.route("**/api/stock/expiring/count", (route) => route.fulfill({ json: { count: 0, days: 3 } }));
  await page.route("**/api/products?*", (route) => route.fulfill({ json: { items: [], next_cursor: null } }));
  await page.route("**/api/auth/logout", (route) => {
    signedIn = false;
    return route.fulfill({ status: 204 });
  });
}

function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on("console", (m) => m.type() === "error" && problems.push(m.text()));
  page.on("pageerror", (e) => problems.push(e.message));
  return problems;
}

test("login page renders, rejects bad credentials, and works under the CSP", async ({ page }) => {
  const problems = watchConsole(page);
  await mockApi(page, "en");
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("dir", "ltr");

  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill("wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toHaveText("Invalid username or password");

  await page.getByLabel("Password").fill("right");
  await page.getByRole("button", { name: "Sign in" }).click();
  const nav = page.getByRole("navigation");
  await expect(nav.getByRole("link", { name: "Products" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Users" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "Roles" })).toHaveCount(0);

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  // The failed login above is the only console error allowed (the browser logs the 401).
  expect(problems.filter((p) => !p.includes("401"))).toEqual([]);
});

test("an Arabic store switches the document to RTL", async ({ page }) => {
  await mockApi(page, "ar");
  await page.goto("/");
  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill("right");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.locator("html")).toHaveAttribute("lang", "ar");
  await expect(page.getByRole("link", { name: "المنتجات" })).toBeVisible();
  // The side nav sits at the inline start, which is the right-hand side in RTL.
  const nav = await page.getByRole("navigation").boundingBox();
  const main = await page.locator("main").boundingBox();
  expect(nav!.x).toBeGreaterThan(main!.x);
});

test("a signed-in session reloads straight into the shell (Arabic from /me)", async ({ page }) => {
  await mockApi(page, "ar");
  await page.goto("/");
  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill("right");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByRole("link", { name: "المنتجات" })).toBeVisible();
});

test.describe("Arabic browser, signed out", () => {
  test.use({ locale: "ar-IQ" });
  test("the login page is Arabic and RTL (text and direction agree)", async ({ page }) => {
    await mockApi(page, "ar");
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "تسجيل الدخول" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
    await expect(page.locator("html")).toHaveAttribute("lang", "ar");
  });
});

test.describe("RTL browser with no translation", () => {
  test.use({ locale: "fa-IR" });
  test("falls back to English text and LTR", async ({ page }) => {
    await mockApi(page, "en");
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("dir", "ltr");
  });
});
